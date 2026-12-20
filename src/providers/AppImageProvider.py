import logging
import glob
import re
import os
import shutil
import tempfile
import filecmp
import shlex
from functools import lru_cache
from xdg import DesktopEntry
from desktop_entry_lib import DesktopEntry as JdDesktopEntry

import dataclasses
from ..models.Settings import Settings
from ..models.AppListElement import AppListElement, InstalledStatus
from ..lib.constants import TMP_DIR, RESOURCE_PATH
from ..lib import terminal
from ..lib.async_utils import idle
from ..lib.ini_config import Config
from ..lib.utils import get_giofile_content_type, gio_copy, get_file_hash, has_appimage_header, \
    remove_special_chars, get_random_string, get_osinfo, extract_terminal_arguments, show_message_dialog, gnu_naturalsize
from ..models.Models import AppUpdateElement, InternalError, DownloadInterruptedException
from typing import Optional, List, TypedDict
from gi.repository import GLib, Gtk, Gdk, Gio
from enum import Enum


class TrashUnavailable(InternalError):
    """The AppImage is still installed. Permanent removal requires confirmation."""


class ExtractedAppImage():
    extraction_folder: str
    desktop_entry: Optional[DesktopEntry.DesktopEntry]
    appimage_file: Gio.File
    desktop_file: Optional[Gio.File]
    icon_file: Optional[Gio.File]
    md5: str
    ctime_ns: int

class AppImageUpdateLogic(Enum):
    REPLACE = 'REPLACE'
    KEEP = 'KEEP'

class AppImageArchitecture:
    UNKNOWN = 'UNKNOWN'
    X86_64 = 'x86_64'
    ARM_64 = 'aarch64'

@dataclasses.dataclass
class AppImageListElement():
    name: str
    description: str
    provider: str
    installed_status: InstalledStatus
    file_path: str
    trusted: bool = False
    is_updatable_from_url = False
    env_variables: List[str] = dataclasses.field(default_factory=lambda: [])
    exec_arguments: str = ''
    desktop_entry: Optional[DesktopEntry.DesktopEntry] = None
    update_logic: Optional[AppImageUpdateLogic] = None
    architecture: Optional[AppImageArchitecture] = None
    updating_from: Optional[any] = None # AppImageListElement
    version: Optional[str] = None
    extracted: Optional[ExtractedAppImage] = None
    local_file: Optional[bool] = None
    external_folder: bool = False
    desktop_file_path: Optional[str] = None
    size: int = 0

    def set_installed_status(self, installed_status: InstalledStatus):
        self.installed_status = installed_status

    def set_trusted(self):
        # A redundant chmod changes ctime and invalidates the metadata cache.
        if not os.access(self.file_path, os.X_OK):
            logging.debug('Chmod file ' + self.file_path)
            os.chmod(self.file_path, 0o755)
        self.trusted = True

    def get_config(self):
        return Config.get_app_config(self)

class AppImageProvider():
    # https://cgit.freedesktop.org/xdg/shared-mime-info/tree/data/freedesktop.org.xml.in#n2114
    supported_mimes = ['application/x-iso9660-appimage', 'application/vnd.appimage', 'application/x-appimage',
                    'application/vnd.efi.iso']

    def __init__(self):
        self.name = 'AppImage'
        self.v2_detector_string = 'AppImages require FUSE to run.'
        self.icon = f"{RESOURCE_PATH}/assets/App-image-logo.png"
        self.desktop_exec_codes = ["%f", "%F",  "%u",  "%U",  "%i",  "%c", "%k"]
        logging.info(f'Activating {self.name} provider')

        self.general_messages = []
        self.update_messages = []

        self.extraction_folder = os.path.join(TMP_DIR, 'appimages')
        self.user_desktop_files_path = os.path.join(GLib.get_home_dir(), '.local', 'share', 'applications')
        self.user_local_share_path = os.path.join(GLib.get_home_dir(), '.local', 'share')
    desk_entry_section_regex = re.compile(r'\[Desktop Entry\][\s\S]*?(?=\n\[)', flags=re.MULTILINE)

    def list_installed(self) -> list[AppImageListElement]:
        default_folder_path = self._get_appimages_default_destination_path()
        manage_from_outside = Settings.settings.get_boolean('manage-files-outside-default-folder')
        output = {}

        if not os.path.exists(self.user_desktop_files_path):
            return []

        default_folder = os.path.realpath(default_folder_path)
        for file_name in sorted(os.listdir(self.user_desktop_files_path)):
            gfile = Gio.File.new_for_path(
                os.path.join(self.user_desktop_files_path, file_name))

            try:
                if os.path.isfile(gfile.get_path()) and get_giofile_content_type(gfile) == 'application/x-desktop':
                    entry = DesktopEntry.DesktopEntry(filename=gfile.get_path())
                    exec_location = entry.getTryExec()
                    if not exec_location:
                        continue  # Ordinary menu entries often have no TryExec.
                    exec_command_data = extract_terminal_arguments(entry.getExec())
                    exec_arguments = shlex.join(exec_command_data['arguments'])

                    if os.path.isfile(exec_location):
                        exec_gfile = Gio.File.new_for_path(exec_location)
                        in_default = os.path.realpath(os.path.dirname(exec_location)) == default_folder
                        app_version = self._get_app_version(None, desktop_entry=entry, return_hash=False)
                        image_stat = os.stat(exec_location)

                        if (manage_from_outside or in_default) and self.can_install_file(exec_gfile):
                            list_element = AppImageListElement(
                                name=entry.getName(),
                                desktop_file_path=gfile.get_path(),
                                description=entry.getComment(),
                                version=(app_version or None),
                                installed_status=InstalledStatus.INSTALLED,
                                file_path=exec_location,
                                provider=self.name,
                                desktop_entry=entry,
                                trusted=True,
                                external_folder=not in_default,
                                exec_arguments=exec_arguments,
                                env_variables=exec_command_data['env_vars'],
                                size=image_stat.st_size,
                            )

                            # A self-update can replace the file without changing the launcher.
                            # Older installations have no recorded image timestamp.
                            stamp = Config.get_app_config(list_element).get('image_ctime_ns')
                            changed = (str(image_stat.st_ctime_ns) != stamp if stamp else
                                       image_stat.st_ctime_ns > os.stat(gfile.get_path()).st_mtime_ns)
                            if changed:
                                version = self._replacement_version(exec_location, image_stat.st_ctime_ns)
                                if version is not None:
                                    list_element.version = version or None

                            # A self-integrating AppImage can create another launcher.
                            # Prefer the managed entry and leave both files on disk.
                            if exec_location not in output or entry.get('X-AppImage-Name', ''):
                                output[exec_location] = list_element
                        else:
                            logging.debug(f'{gfile.get_path()} skipped because {exec_location} is not a supported file type')
                    else:
                        logging.debug(f'{gfile.get_path()} skipped because {exec_location} does not exists on the filesystem')

            except Exception as e:
                logging.warn(e)

        return list(output.values())

    @staticmethod
    def _select_desktop_entry(folder, image_path):
        # A bundle can also ship launchers for helper apps. Prefer a visible
        # application matching the image name, then use a stable filename order.
        stem = os.path.basename(image_path).casefold().removesuffix('.appimage')
        root = os.path.realpath(folder)
        candidates = []
        for name in sorted(glob.glob('*.desktop', root_dir=root)):
            path = os.path.join(root, name)
            if not os.path.isfile(path) or not os.path.realpath(path).startswith(root + os.sep):
                continue
            try:
                entry = DesktopEntry.DesktopEntry(path)
                desktop_id = name.removesuffix('.desktop').split('.')[-1]
                matches = [len(label) for label in (desktop_id, entry.getName())
                           if label and re.match(re.escape(label.casefold()) + r'($|[-_. ])', stem)]
                visible = not (entry.getHidden() or entry.getNoDisplay())
                score = (entry.getType() == 'Application', visible, max(matches, default=0))
                candidates.append((score, entry))
            except Exception as error:
                logging.debug('Could not parse launcher %s: %s', name, error)
        if candidates:
            return max(candidates, key=lambda item: item[0])[1]

    @lru_cache(maxsize=128)
    def _replacement_version(self, path, ctime_ns):
        # Cache by file revision. Listing must never execute an AppImage, hash
        # the full payload, or overwrite the user's desktop entry.
        with tempfile.TemporaryDirectory() as folder:
            for command in (
                ['7zz', 'x', path, f'-o{folder}', '-y', '-bso0', '-bsp0', '*.desktop'],
                ['dwarfsextract', f'--input={path}', f'--output={folder}', '--pattern=*.desktop'],
            ):
                try:
                    terminal.sandbox_sh(command, error_quiet=True)
                    entry = self._select_desktop_entry(folder, path)
                    if entry:
                        return entry.get('X-AppImage-Version', '')
                except Exception as error:
                    logging.debug('Could not read replacement metadata with %s: %s', command[0], error)
        return None  # Keep the installed version if extraction failed.

    def is_installed(self, el: AppImageListElement) -> bool:
        return bool(el.desktop_file_path and os.path.isfile(el.desktop_file_path)
                    and el.file_path and os.path.isfile(el.file_path))

    def get_icon(self, el: AppImageListElement) -> Gtk.Image:
        icon_path = None

        if el.desktop_entry:
            icon_path = el.desktop_entry.getIcon()

        if icon_path and os.path.isfile(icon_path):
            return Gtk.Image.new_from_file(icon_path)
        else:
            icon_theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())

            if icon_path and icon_theme.has_icon(icon_path):
                return Gtk.Image.new_from_icon_name(icon_path)

            # Never unpack an installed app on the GTK thread for a missing
            # icon. Reload metadata can restore it in the background.
            if el.installed_status is InstalledStatus.INSTALLED:
                return Gtk.Image(icon_name='gl-application-x-executable-symbolic')

            extracted = self._load_appimage_metadata(el)

            if extracted.icon_file and os.path.exists(extracted.icon_file.get_path()):
                return Gtk.Image.new_from_file(extracted.icon_file.get_path())

        return Gtk.Image(icon_name='gl-application-x-executable-symbolic')

    def get_description(self, el: AppImageListElement) -> str:
        if el.desktop_entry:
            return el.desktop_entry.getComment()

        return ''

    def refresh_data(self, el: AppImageListElement):
        if el.desktop_entry:
            el.name = el.desktop_entry.getName()

        extracted = self._load_appimage_metadata(el)
        if extracted.desktop_entry:
            el.name = extracted.desktop_entry.getName()
            el.version = self._get_app_version(extracted, return_hash=False) or None

    def refresh_arch(self, el: AppImageListElement):
        el.architecture = self.get_elf_arch(el)

    def uninstall(self, el: AppImageListElement, force_delete=False, remove_configuration=True):
        logging.info(f'Removing {el.file_path}')

        if force_delete:
            os.remove(el.file_path)
        else:
            message = _('Could not move the AppImage to the trash.')
            try:
                trashed = Gio.File.new_for_path(el.file_path).trash(None)
            except Exception as error:
                raise TrashUnavailable(message) from error
            if not trashed:
                raise TrashUnavailable(message)

        if el.desktop_entry:
            launcher = el.desktop_entry.getFileName()
            os.remove(launcher)

            # Icon can point to a shared theme or a user-selected file. Only
            # clean up the specific icon path generated by install_file.
            icon = el.desktop_entry.getIcon()
            icons_dir = os.path.join(os.path.dirname(el.file_path), '.icons')
            icon_base = os.path.join(icons_dir, os.path.splitext(os.path.basename(launcher))[0])
            if (el.desktop_entry.get('X-AppImage-Name', '') and not os.path.islink(icons_dir)
                    and icon in (icon_base + '.png', icon_base + '.svg')
                    and not os.path.islink(icon) and os.path.isfile(icon)):
                os.remove(icon)

        if remove_configuration:
            Config.delete_app_config(el)

        el.set_installed_status(InstalledStatus.NOT_INSTALLED)

    def run(self, el: AppImageListElement):
        if not el.trusted:
            return

        installed = el.installed_status is InstalledStatus.INSTALLED
        if self._is_nixos():
            try:
                self._nixos_checks()
            except Exception:
                if not installed:
                    raise
                # Some NixOS installations handle AppImages natively.
                logging.info('appimage-run is unavailable, trying the installed launcher')
            else:
                self._run_filepath(el, use_appimage_run=True)
                return

        if not installed:
            self._run_filepath(el)
            return

        if el.desktop_file_path:
            try:
                terminal.host_sh(['which', 'gtk-launch'])
            except Exception:
                logging.warning('gtk-launch is missing, falling back to executable launch')
            else:
                terminal.host_threaded_sh(['gtk-launch', os.path.basename(el.desktop_file_path)],
                                          callback=self._check_launch_output, return_stderr=True)
                return
        self._run_from_desktopentry(el)

    def can_install_file(self, file: Gio.File) -> bool:
        return get_giofile_content_type(file) in self.supported_mimes

    def is_updatable(self, el: AppImageListElement) -> bool:
        for item in self.list_installed():
            if item.name == el.name:
                return True

        return False

    @staticmethod
    def _new_filename(entry, source_path, version, destination):
        name = remove_special_chars(entry.getName().strip().replace(' ', '_')).strip('.')
        if not name:
            name = remove_special_chars(os.path.splitext(os.path.basename(source_path))[0]).strip('.') or 'AppImage'
        suffix = '.AppImage'
        if Settings.settings.get_boolean('exec-as-name-for-terminal-apps') and entry.getTerminal():
            executable = os.path.basename(extract_terminal_arguments(entry.getExec())['executable'])
            if executable not in ('', '.', '..', 'AppRun', 'AppDir'):
                name = executable
            else:
                name = name.lower()
            suffix = ''
        else:
            name = re.sub(r'(?i)\.appimage$', '', name)
        candidate = name + suffix
        index = 0
        version = remove_special_chars((version or '').replace('.', '_'))
        while os.path.lexists(os.path.join(destination, candidate)):
            extra = version if index == 0 and version else str(index + 1)
            candidate = f'{name}_{extra}{suffix}'
            index += 1
        return candidate

    def install_file(self, el: AppImageListElement, *, metadata_only=False):
        logging.info('Installing appimage: ' + el.file_path)
        el.installed_status = InstalledStatus.INSTALLING
        extracted_appimage: Optional[ExtractedAppImage] = None
        previous = el.updating_from if el.update_logic == AppImageUpdateLogic.REPLACE else None
        appimages_destination_path = (os.path.dirname(previous.file_path) if previous else
                                      self._get_appimages_default_destination_path())

        try:
            extracted_appimage = self._load_appimage_metadata(el)
            if not extracted_appimage.desktop_entry or not extracted_appimage.desktop_file:
                raise InternalError(_('The AppImage does not contain a valid desktop entry'))
            jd_desktop_entry = JdDesktopEntry.from_file(extracted_appimage.desktop_file.get_path())
            version = self._get_app_version(extracted_appimage, return_hash=False)
            el.version = version
            os.makedirs(appimages_destination_path, exist_ok=True)
            source_path = extracted_appimage.appimage_file.get_path()
            in_place = (not previous and Settings.settings.get_boolean('move-appimage-on-integration')
                        and os.path.samefile(os.path.dirname(source_path), appimages_destination_path))
            if previous:
                appimage_filename = os.path.basename(previous.file_path)
                dest_desktop_file_path = previous.desktop_file_path
                prefixed_filename = os.path.splitext(os.path.basename(dest_desktop_file_path))[0]
            else:
                appimage_filename = (os.path.basename(source_path) if in_place else self._new_filename(
                    extracted_appimage.desktop_entry, source_path, version, appimages_destination_path))
                stem = os.path.splitext(appimage_filename)[0].replace(' ', '_')
                prefixed_filename = stem
                index = 1
                while os.path.lexists(os.path.join(self.user_desktop_files_path, prefixed_filename + '.desktop')):
                    prefixed_filename = f'{stem}_{index}'
                    index += 1
                dest_desktop_file_path = os.path.join(self.user_desktop_files_path, prefixed_filename + '.desktop')

            dest_appimage_file = Gio.File.new_for_path(
                os.path.join(appimages_destination_path, appimage_filename))
            if not metadata_only:
                if previous:
                    # Stage on the destination filesystem. A failed copy (e.g. low
                    # disk space) must leave the previous executable intact.
                    with tempfile.TemporaryDirectory(dir=appimages_destination_path) as staging:
                        staged = os.path.join(staging, appimage_filename)
                        shutil.copyfile(source_path, staged)
                        os.chmod(staged, 0o755)
                        os.replace(staged, dest_appimage_file.get_path())
                elif not in_place and not gio_copy(extracted_appimage.appimage_file, dest_appimage_file):
                    raise InternalError('Error while moving appimage file to the destination folder')

                el.file_path = dest_appimage_file.get_path()
                el.set_trusted()

            # copy the icon file
            icon_file = None
            dest_appimage_icon_file = None
            if extracted_appimage.desktop_entry:
                icon_file = extracted_appimage.icon_file

            if icon_file and os.path.exists(icon_file.get_path()):
                icons_folder = os.path.join(appimages_destination_path, '.icons')
                if not os.path.exists(icons_folder):
                    os.mkdir(icons_folder)

                i, icon_file_ext = os.path.splitext(icon_file.get_path())
                dest_appimage_icon_file_path = os.path.join(appimages_destination_path, '.icons', prefixed_filename)
                dest_appimage_icon_file = Gio.File.new_for_path(
                    f'{dest_appimage_icon_file_path}{icon_file_ext}')

                gio_copy(icon_file, dest_appimage_icon_file)

            # Move .desktop file to its default location
            if not os.path.exists(self.user_desktop_files_path):
                os.makedirs(self.user_desktop_files_path)

            # Get default exec arguments shipped by this version of the appimage
            term_arguments = extract_terminal_arguments(extracted_appimage.desktop_entry.getExec())
            exec_arguments = term_arguments['arguments']
            new_default_exec_arguments = shlex.join(exec_arguments)

            # Only preserve the previous exec arguments if the user actually customized them,
            # i.e. they differ from the default that was shipped with the version being replaced.
            # Otherwise, an update that ships a new set of default arguments would always be
            # silently discarded in favor of the old, no-longer-relevant defaults.
            if previous:
                previous_config = Config.get_app_config(previous)
                previous_default_exec_arguments = previous_config.get('default_exec_arguments', '')

                if previous.exec_arguments != previous_default_exec_arguments:
                    exec_arguments = shlex.split(previous.exec_arguments)

            el.exec_arguments = shlex.join(exec_arguments)
            el.env_variables = list(previous.env_variables if previous else term_arguments['env_vars'])
            if not any(var.startswith('DESKTOPINTEGRATION=') for var in el.env_variables):
                el.env_variables.append('DESKTOPINTEGRATION=1')

            jd_desktop_entry.TryExec = dest_appimage_file.get_path()
            jd_desktop_entry.Exec = shlex.join(['env', *el.env_variables, dest_appimage_file.get_path(), *exec_arguments])

            if el.update_logic is AppImageUpdateLogic.KEEP:
                v_version = self._get_app_version(extracted_appimage, return_hash=True)
                final_app_name = extracted_appimage.desktop_entry.getName() + f' ({v_version})'
                jd_desktop_entry.Name.default_text = final_app_name

            desktop_icon = f'applications-other'
            if dest_appimage_icon_file:
                desktop_icon = f"{dest_appimage_icon_file.get_path()}"

            jd_desktop_entry.Icon = desktop_icon

            for a, action in jd_desktop_entry.Actions.items():
                a_exec_args = extract_terminal_arguments(action.Exec)
                action.Icon = desktop_icon
                action.Exec = shlex.join([dest_appimage_file.get_path(), *a_exec_args['arguments']])

            if version:
                jd_desktop_entry.CustomKeys['X-AppImage-Version'] = version
            jd_desktop_entry.CustomKeys['X-AppImage-Name'] = extracted_appimage.desktop_entry.getName()
            desktop_file_content = jd_desktop_entry.get_text()

            # finally, write the new .desktop file
            if (not os.path.exists(self.user_desktop_files_path)) and os.path.exists(self.user_local_share_path):
                os.mkdir(self.user_desktop_files_path)

            with open(dest_desktop_file_path, 'w+') as desktop_file_python_dest:
                desktop_file_python_dest.write(desktop_file_content)

            if os.path.exists(dest_desktop_file_path):
                el.desktop_entry = DesktopEntry.DesktopEntry(filename=dest_desktop_file_path)
                el.desktop_file_path = dest_desktop_file_path
                el.installed_status = InstalledStatus.INSTALLED
                el.name = el.desktop_entry.getName()
                el.description = el.desktop_entry.getComment()

            app_config = Config.get_app_config(el)
            app_config['default_exec_arguments'] = new_default_exec_arguments
            app_config['image_ctime_ns'] = str(os.stat(el.file_path).st_ctime_ns)
            Config.set_app_config(el, app_config)

        except Exception as e:
            logging.error('Appimage installation error: ' + str(e))
            raise e

        if not metadata_only and Settings.settings.get_boolean('move-appimage-on-integration'):
            if not in_place and not os.path.samefile(os.path.dirname(source_path), appimages_destination_path):
                logging.info('Deleting original appimage file from: '  + extracted_appimage.appimage_file.get_path())
                if not extracted_appimage.appimage_file.delete(None):
                    raise InternalError('Cannot delete original file')

        update_dkt_db = terminal.host_sh(['update-desktop-database', self.user_desktop_files_path, '-q'], return_stderr=True)
        logging.debug(update_dkt_db)

        el.updating_from = None

    def reload_metadata(self, el: AppImageListElement):
        if not (el.installed_status is InstalledStatus.INSTALLED):
            return

        logging.info(f'Reloading metadata for {el.file_path}')
        # Reuse the normal update path for launch arguments and environment
        # variables, without moving or uninstalling the user's executable.
        refreshed = dataclasses.replace(
            el, extracted=None, size=os.stat(el.file_path).st_size,
            update_logic=AppImageUpdateLogic.REPLACE, updating_from=el,
        )
        self.install_file(refreshed, metadata_only=True)
        refreshed.update_logic = None
        vars(el).update(vars(refreshed))

    def get_appimage_type(self, el: AppImageListElement) -> str:
        # https://github.com/AppImage/AppImageSpec/blob/fb05d9e1b8b8616dbeb7491303edc537dca573f3/draft.md#type-1-image-format

        appimage_type = 0
        with open(el.file_path, 'rb') as f:
            magic = f.read(11)[-3:]

            if magic == b'\x41\x49\x01':  # 0x414901
                appimage_type = 1
            elif magic == b'\x41\x49\x02':  # 0x414902
                appimage_type = 2

        return str(appimage_type)

    def create_list_element_from_file(self, file: Gio.File, return_new_el=False) -> AppImageListElement:
        if not self.can_install_file(file):
            raise InternalError(message='This file type is not supported')

        app_name: str = os.path.basename(file.get_parse_name())
        preview_enabled = False

        file_size = os.stat(file.get_path()).st_size
        el = AppImageListElement(
            name=re.sub(r'\.appimage$', '', app_name, count=1, flags=re.IGNORECASE),
            description='',
            version=None,
            provider=self.name,
            installed_status=InstalledStatus.NOT_INSTALLED,
            file_path=file.get_path(),
            size=file_size,
            desktop_entry=None,
            local_file=True,
            trusted=(not preview_enabled)
        )

        el.architecture = self.get_elf_arch(el)

        if return_new_el:
            return el

        # A file in the destination directory isn't integrated until there
        # is a launcher for it. Never redirect a new import to an unlisted copy.
        installations = self.list_installed()
        for installed in installations:
            if installed.file_path == el.file_path:
                return installed
        for installed in installations:
            if installed.size == file_size and filecmp.cmp(installed.file_path, el.file_path, shallow=False):
                return installed

        return el

    def extraction_folder_cleanup(self):
        logging.debug(f'Clearing {self.extraction_folder}')
        if os.path.exists(self.extraction_folder):
            shutil.rmtree(self.extraction_folder)
            os.makedirs(self.extraction_folder)

    def update_exec_arguments(self, el:AppImageListElement, arg_string: str):
        arg_string = arg_string.replace("\n", "")

        if not el.desktop_file_path:
            raise Exception('desktop_file_path not specified')

        desktop_file_content = ''
        entry = DesktopEntry.DesktopEntry(filename=el.desktop_file_path)
        with open(el.desktop_file_path, 'r') as desktop_file:
            desktop_file_content = desktop_file.read()
            exec_command = shlex.split(entry.getExec())[0]
            exec_command += f' {arg_string}'

            # replace executable path
            desktop_file_content = re.sub(
                r'^Exec=.*$',
                f"Exec={exec_command}",
                desktop_file_content,
                flags=re.MULTILINE
            )

        with open(el.desktop_file_path, 'w') as desktop_file:
            desktop_file.write(desktop_file_content)

    def update_desktop_file(self, el: AppImageListElement):
        if not el.desktop_file_path:
            raise Exception('desktop_file_path not specified')

        jd_desktop_file = JdDesktopEntry.from_file(el.desktop_file_path)

        tryexec_command = jd_desktop_file.TryExec
        exec_arguments = el.exec_arguments
        env_vars = shlex.join(el.env_variables)

        if exec_arguments:
            exec_arguments = f' {exec_arguments}'

        if env_vars:
            env_vars = f'env {env_vars} '

        exec_command = ''.join([
            env_vars,
            shlex.quote(tryexec_command),
            exec_arguments
        ])

        jd_desktop_file.Exec = exec_command
        jd_desktop_file.write_file(el.desktop_file_path)

        el.desktop_entry = DesktopEntry.DesktopEntry(filename=el.desktop_file_path)

    def update_from_url(self, manager, el: AppImageListElement, status_cb: callable) -> AppImageListElement | None:
        try:
            update_file_path, _etag = manager.download(status_cb)
            return self.install_update(el, update_file_path)
        except DownloadInterruptedException:
            return None
        finally:
            manager.cleanup()

    def install_update(self, el: AppImageListElement, update_file_path: str) -> AppImageListElement:
        update_gfile = Gio.File.new_for_path(update_file_path)
        if not has_appimage_header(update_file_path) or not self.can_install_file(update_gfile):
            raise InternalError(_('The downloaded file is not a valid appimage, please check if the provided URL is correct'))

        list_element = self.create_list_element_from_file(update_gfile, return_new_el=True)

        list_element.update_logic = AppImageUpdateLogic.REPLACE
        list_element.updating_from = el
        self.install_file(list_element)

        list_element.updating_from = None
        list_element.update_logic = None

        return list_element

    def is_app_running(self, el: AppImageListElement) -> bool: 
        if not el.file_path:
            return False

        running = terminal.host_sh(["ps", "-eo", "exe"])
        spl = running.split('\n')

        # On systems with a symlinked home, ps may show the canonical path.
        return bool({el.file_path, os.path.realpath(el.file_path)}.intersection(
            line.strip() for line in spl
        ))

    # Private methods
    @staticmethod
    def _is_nixos():
        try:
            info = get_osinfo()
        except OSError:
            return False
        return bool(re.search(r"""^(?:ID|NAME)=["']?nixos["']?$""", info, re.I | re.M))

    def _run_filepath(self, el: AppImageListElement, *, use_appimage_run=False):
        args = shlex.split(el.desktop_entry.getExec()) if el.desktop_entry else []
        cmd = []
        # Keep env assignments ahead of the executable or runner.
        if args and os.path.basename(args[0]) == 'env':
            cmd.append(args.pop(0))
            while args and re.match(r'\w+=', args[0]):
                cmd.append(args.pop(0))
        if use_appimage_run:
            if args and os.path.basename(args[0]) == 'appimage-run':
                cmd.append(args.pop(0))
            else:
                cmd.append('appimage-run')
        # A preview's embedded executable (e.g. AppRun) refers to the mounted image.
        cmd.append(el.file_path)
        cmd.extend(arg for arg in args[1:] if arg not in self.desktop_exec_codes)
        terminal.host_threaded_sh(cmd, callback=self._check_launch_output, return_stderr=True)

    def _run_from_desktopentry(self, el: AppImageListElement):
        cmd = shlex.split(el.desktop_entry.getExec())
        cmd = [i for i in cmd if i not in self.desktop_exec_codes]

        terminal.host_threaded_sh(cmd, callback=self._check_launch_output, return_stderr=True)

    def _nixos_checks(self):
        try:
            terminal.host_sh(['which', 'appimage-run'])
        except Exception as e:
            msg = _("Running AppImages on NixOS requires appimage-run")
            raise Exception(msg)

    @idle
    def _check_launch_output(self, output: str):
        output = output.strip()

        if output:
            # Printing the output might help folks who run
            # run AppShelf from the terminal
            print(output)

            if self.v2_detector_string in output:
                show_message_dialog(
                    _('AppImages require FUSE to run. You might still be able to run it with --appimage-extract-and-run in the command line arguments. \n\nClick the link below for more information. \n{url}'.format(
                        url='<a href="https://github.com/AppImage/AppImageKit/wiki/FUSE">https://github.com/AppImage/AppImageKit/wiki/FUSE</a>'
                    )),
                    markup=True
                )

    def _extract_appimage(self, el: AppImageListElement) -> str:
        random_str = get_random_string()
        dest_path = os.path.join(self.extraction_folder, f'appshelf_{random_str}')

        file = Gio.File.new_for_path(el.file_path)

        if not os.path.exists(f'{dest_path}'):
            os.makedirs(f'{dest_path}')

        logging.debug(f'Created temporary folder at {dest_path}')

        ###############################################################################

        # We use 7zip to extract the content of the appimage bundle
        # Old versions of Gear Lever used the --appimage-extract command, which is not
        # supported by all the appimage packages

        ###############################################################################

        squashfs_root_folder = os.path.join(dest_path, 'squashfs-root')
        use_appimage_extract = False
        use_7zz = False
        use_unsquashfs = False
        use_dwarf = False
        block_unsafe_extractor = Settings.settings.get_boolean('block-unsafe-extractor')


        try:
            terminal.sandbox_sh(['dwarfsck', f'--input={file.get_path()}', '-q', '-detail=0', '--no-check'], error_quiet=True)
            use_dwarf = True
        except:
            use_7zz = True
            logging.info('Filesystem is not dwarfsck')

        if use_dwarf:
            os.mkdir(squashfs_root_folder)
            logging.info(f'Exctracting with dwarfsextract to {squashfs_root_folder}')

            try:
                terminal.sandbox_sh(['dwarfsextract', f'--input={file.get_path()}', f'--output={squashfs_root_folder}',
                                        '--pattern=**.png','--pattern=**.svg', '--pattern=**.desktop', '--pattern=.DirIcon'])
            except Exception as e:
                logging.error('Extraction with dwarfsextract failed')
                logging.error(str(e))
                use_appimage_extract = True

        if use_7zz:
            try:
                terminal.sandbox_sh(['7zz', 't', file.get_path(), '-y', '-bso0', '-bsp0'])
                z7zoutput = terminal.sandbox_sh(['7zz', 'x', file.get_path(), f'-o{squashfs_root_folder}', '-y', '-bso0', '-bsp0',
                                                    '-ir!*.png', '-ir!*.svg', '-ir!*.desktop',
                                                    '-xr!*.desktop*/', '-xr!*.svg*/', '-xr!*.png*/',
                                                    '-ir0!.DirIcon'
                                                ], cwd=dest_path)
                logging.debug('=== 7zz log ===')
                logging.debug(z7zoutput)
                logging.debug(f'=== end 7zz log ===')
            except Exception as e:

                if glob.glob('*.desktop', root_dir=squashfs_root_folder) and \
                    glob.glob('*.png', root_dir=squashfs_root_folder) or glob.glob('*.svg', root_dir=squashfs_root_folder):
                    logging.warning('Extraction with 7zz failed, but the required files have been extracted')
                else:
                    logging.error('Extraction with 7zz failed')
                    logging.error(str(e))
                    use_unsquashfs = True

        if  use_unsquashfs:
            logging.debug('Testing with unsquashfs')
            appimage_offset = terminal.sandbox_sh(['get_appimage_offset', file.get_path()])

            try:
                terminal.sandbox_sh(['unsquashfs', '-o', appimage_offset, '-l', file.get_path()])
                terminal.sandbox_sh(['unsquashfs', '-o', appimage_offset, '-d', squashfs_root_folder, file.get_path()])
            except Exception as e:
                logging.error('Extraction with unsquashfs failed')
                logging.error(str(e))
                use_appimage_extract = True

        if block_unsafe_extractor and use_appimage_extract:
            raise InternalError(
                _("Any attempts at loading this app's metadata failed; if you want proceed using appimage-extract, please disable the security option in the settings.")
            )

            raise Exception('blocked by security setting')

        if (block_unsafe_extractor == False) and use_appimage_extract:
            logging.info('Extracting with appimage-extract')
            cloned_file = Gio.File.new_for_path(f'{dest_path}/app.appimage')
            gio_copy(file, cloned_file)
            terminal.sandbox_sh(['chmod', '+x', cloned_file.get_path()])
            terminal.sandbox_sh([cloned_file.get_path(), '--appimage-extract'], cwd=dest_path)

        return squashfs_root_folder

    def _load_appimage_metadata(self, el: AppImageListElement) -> ExtractedAppImage:
        ctime_ns = os.stat(el.file_path).st_ctime_ns
        if el.extracted and el.extracted.ctime_ns == ctime_ns:
            return el.extracted

        file = Gio.File.new_for_path(el.file_path)

        icon_file: Optional[Gio.File] = None
        desktop_file: Optional[Gio.File] = None
        desktop_entry: Optional[DesktopEntry.DesktopEntry] = None

        # hash file
        md5_hash = get_file_hash(file)
        temp_file_name = 'appshelf_appimage_' + md5_hash
        tmp_folder = Gio.File.new_for_path(f'{self.extraction_folder}/{temp_file_name}')

        if tmp_folder.query_exists():
            shutil.rmtree(tmp_folder.get_path())

        if tmp_folder.make_directory_with_parents(None):
            mounted_appimage_path = self._extract_appimage(el)
            extraction_folder = Gio.File.new_for_path(mounted_appimage_path)

            try:
                if not extraction_folder.query_exists():
                    raise InternalError('Missing mounted extraction folder ' + mounted_appimage_path)

                # Update downloads have temporary names, unlike their destination.
                selected = self._select_desktop_entry(mounted_appimage_path, (el.updating_from or el).file_path)
                if selected:
                    gdesk_file = Gio.File.new_for_path(selected.getFileName())
                    desktop_file = Gio.File.new_for_path(f'{tmp_folder.get_path()}/app.desktop')
                    gio_copy(file=gdesk_file, destination=desktop_file)

                desktop_entry_icon = None
                if desktop_file:
                    desktop_entry = DesktopEntry.DesktopEntry(desktop_file.get_path())
                    desktop_entry_icon = desktop_entry.getIcon()
                    desktop_entry_icon = re.sub(r"\.(png|svg)$", '', desktop_entry_icon)

                if desktop_entry:
                    # https://github.com/AppImage/AppImageSpec/blob/master/draft.md#the-filesystem-image

                    tmp_icon_file: Optional[Gio.File] = None
                    
                    if not tmp_icon_file:
                        # if icon file is still not found, let's try with .DirIcon file
                        diricon = Gio.File.new_for_path(
                            os.path.join(extraction_folder.get_path(), '.DirIcon')
                        )

                        if diricon.query_exists():
                            diricon_ct = get_giofile_content_type(diricon)

                            # https://docs.appimage.org/reference/appdir.html
                            if diricon_ct in ['image/png', 'image/svg', 'image/svg+xml']:
                                tmp_icon_file = diricon
                            elif diricon_ct in ['text/plain']:
                                with open(diricon.get_path(), 'r') as f:
                                    possible_icon_path = f.read()
                                    diricon_linked_to = Gio.File.new_for_path(possible_icon_path)

                                    if diricon_linked_to.query_exists() and \
                                        get_giofile_content_type(diricon_linked_to) in ['image/png']:
                                        tmp_icon_file = diricon_linked_to
                    
                    if not tmp_icon_file and desktop_entry_icon:
                        icon_xt_f = None
                        for icon_xt in ['.svg', '.png']:
                            icon_xt_f = Gio.File.new_for_path(extraction_folder.get_path() + f'/{desktop_entry_icon}{icon_xt}')

                            if icon_xt_f.query_exists():
                                tmp_icon_file = icon_xt_f
                                break

                        if (not icon_xt_f.query_exists()) or (get_giofile_content_type(icon_xt_f) not in ['image/svg+xml', 'image/svg']):
                            # always prefer svg(s) to png(s)
                            # if a png is not found in the root of the filesystem, try somewhere else

                            icons_folder_prefix = '/usr/share/icons/hicolor'
                            icon_try_paths = [
                                extraction_folder.get_path() + f'{icons_folder_prefix}/scalable/apps/{desktop_entry_icon}.svg',
                                extraction_folder.get_path() + f'{icons_folder_prefix}/512x512/apps/{desktop_entry_icon}.png',
                                extraction_folder.get_path() + f'{icons_folder_prefix}/256x256/apps/{desktop_entry_icon}.png',
                                extraction_folder.get_path() + f'{icons_folder_prefix}/128x128/apps/{desktop_entry_icon}.png',
                                extraction_folder.get_path() + f'{icons_folder_prefix}/96x96/apps/{desktop_entry_icon}.png'
                            ]

                            for icon_xt in icon_try_paths:
                                logging.debug('Looking for icon in: ' + icon_xt)
                                icon_xt_f = Gio.File.new_for_path(icon_xt)

                                if icon_xt_f.query_exists():
                                    tmp_icon_file = icon_xt_f
                                    break

                    if tmp_icon_file:
                        _, tmp_icon_ext = os.path.splitext(tmp_icon_file.get_path())
                        if not tmp_icon_ext:
                            tmp_icon_ext = {'image/png': '.png', 'image/svg': '.svg', 'image/svg+xml': '.svg'}.get(
                                get_giofile_content_type(tmp_icon_file), '')
                        icon_file = Gio.File.new_for_path(f'{tmp_folder.get_path()}/icon{tmp_icon_ext}')
                        gio_copy(file=tmp_icon_file, destination=icon_file)

            except Exception as e:
                logging.error(str(e))

        result = ExtractedAppImage()
        result.desktop_entry = desktop_entry
        result.extraction_folder = tmp_folder.get_path()
        result.appimage_file = file
        result.desktop_file = desktop_file
        result.icon_file = icon_file
        result.md5 = md5_hash
        result.ctime_ns = ctime_ns

        if el.installed_status is not InstalledStatus.INSTALLED:
            el.desktop_entry = desktop_entry
        el.extracted = result

        return result

    def _get_appimages_default_destination_path(self) -> str:
        folder = Settings.settings.get_string('appimages-default-folder')
        return re.sub(r'^~', GLib.get_home_dir(), folder)

    def _get_app_version(self, extracted_appimage: Optional[ExtractedAppImage], desktop_entry: Optional[DesktopEntry] = None, return_hash=True):
        if not desktop_entry:
            desktop_entry = extracted_appimage.desktop_entry

        version = desktop_entry.get('X-AppImage-Version', '')

        if (not version) and extracted_appimage and return_hash:
            version = extracted_appimage.md5[0:6]

        return version

    def get_elf_arch(self, el: AppImageListElement) -> AppImageArchitecture:
        file_brief = terminal.sandbox_sh(['file', '--brief', '--exclude-quiet=apptype', '--exclude-quiet=ascii',
                                                     '--exclude-quiet=compress', '--exclude-quiet=csv', '--exclude-quiet=elf',
                                                     '--exclude-quiet=encoding', '--exclude-quiet=tar', '--exclude-quiet=cdf',
                                                     '--exclude-quiet=json', '--exclude-quiet=simh', '--exclude-quiet=text', '--exclude-quiet=tokens',
                                                     el.file_path])

        aarch = AppImageArchitecture.UNKNOWN
        file_brief = file_brief.lower()

        if 'aarch64' in file_brief or ' arm ' in file_brief:
            aarch = AppImageArchitecture.ARM_64
        elif 'x86-64' in file_brief or 'x86_64' in file_brief:
            aarch = AppImageArchitecture.X86_64

        return aarch
