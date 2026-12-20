import logging
import hashlib
import os
import traceback
import platform
from typing import Optional
from gi.repository import Gtk, GObject, Adw, Gdk, Gio, Pango, GLib

from .lib.ini_config import Config
from .UpdateQueue import UpdateQueue
from .models.GithubUpdater import GithubRateLimitError
from .models.Models import InternalError
from .models.UpdateManager import UpdateManager
from .models.UpdateManagerChecker import UpdateManagerChecker
from .models.AppListElement import InstalledStatus
from .providers.AppImageProvider import AppImageListElement, AppImageUpdateLogic, TrashUnavailable
from .providers.providers_list import appimage_provider
from .lib.async_utils import _async, idle, debounce
from .lib.utils import url_is_valid, get_application_window, show_message_dialog, gnu_naturalsize
from .components.CustomComponents import CenteringBox, LabelStart
from .components.AppDetailsConflictModal import AppDetailsConflictModal
from .components.AdwEntryRowDefault import AdwEntryRowDefault


class AppDetails(Gtk.ScrolledWindow):
    """The presentation screen for an application"""
    __gsignals__ = {
        "uninstalled-app": (GObject.SIGNAL_RUN_FIRST, GObject.TYPE_NONE, (object, )),
        "installation-ended": (GObject.SIGNAL_RUN_FIRST, GObject.TYPE_NONE, (object, )),
        "update-invalidated": (GObject.SIGNAL_RUN_FIRST, GObject.TYPE_NONE, (object, )),
        "update-checked": (GObject.SignalFlags.RUN_FIRST, None, (object, object, object)),
    }

    UPDATE_BTN_LABEL = _('Update')
    BTN_SAVE = _('Save')
    BTN_SAVED = _('Saved')
    UPDATE_BTN_ERROR = _('Invalid data')
    CANCEL_UPDATE = _('Cancel update')
    UPDATE_FETCHING = _('Checking updates...')
    UPDATE_NOT_AVAIL_BTN_LABEL = _('No updates available')
    UPDATE_NO_MATCH_BTN_LABEL = _('Release file not found')
    UPDATE_INFO_EMBEDDED = _('This application includes update information provided by the developer')
    UPDATE_INFO_NOT_EMBEDDED = _('Manage update details for this application')


    def __init__(self, queue: UpdateQueue):
        super().__init__()
        self.queue = queue
        self.queue.connect('changed', self.on_job_changed)
        self.installing = None
        self.ACTION_ROW_ICON_SIZE = 34
        self.EXTRA_DATA_SPACING = 20
        self.minimal_ui = False

        self.app_list_element: AppImageListElement | None = None
        self.common_btn_css_classes = ['big-btn', 'text-button']

        self.main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=10, margin_bottom=10, margin_start=20, margin_end=20)

        # 1st row
        self.details_row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.icon_slot = Gtk.Box()

        title_col = CenteringBox(orientation=Gtk.Orientation.VERTICAL, hexpand=True, spacing=2, margin_top=5)
        self.title = Gtk.Label(label='', css_classes=['title-1'], hexpand=True, halign=Gtk.Align.CENTER, wrap=True)
        self.app_subtitle = Gtk.Label(
            label='',
            halign=Gtk.Align.CENTER,
            css_classes=['dim-label', 'subtitle'],
            ellipsize=Pango.EllipsizeMode.END,
            max_width_chars=50,
            lines=2,
            justify=Gtk.Justification.CENTER,
            selectable=True,
        )

        self.app_info_pills = Adw.ToggleGroup(can_target=False, css_classes=['round'], 
                                              halign=Gtk.Align.CENTER,
                                              margin_top=20,
                                              margin_bottom=10)

        [title_col.append(el) for el in [self.title, self.app_subtitle]]

        self.source_selector_hdlr = None
        self.source_selector = Gtk.ComboBoxText()
        self.source_selector_revealer = Gtk.Revealer(child=self.source_selector, transition_type=Gtk.RevealerTransitionType.CROSSFADE)

        # Action buttons
        self.primary_action_button = Gtk.Button(label='', valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER, 
                                                css_classes=self.common_btn_css_classes, width_request=200)
        self.secondary_action_button = Gtk.Button(label='', valign=Gtk.Align.CENTER, 
                                            css_classes=self.common_btn_css_classes, width_request=200)
        self.update_action_button = Gtk.Button(
            label=_('Update'), 
            valign=Gtk.Align.CENTER, 
            width_request=200,
            css_classes=[*self.common_btn_css_classes, 'suggested-action'],
            visible=False
        )

        action_buttons_row = CenteringBox(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=20)
        self.primary_action_button.connect('clicked', self.on_primary_action_button_clicked)
        self.secondary_action_button.connect('clicked', self.on_secondary_action_button_clicked)
        self.update_action_button.connect('clicked', self.update_action_button_clicked)
        
        self.primary_action_buttons_row = CenteringBox(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        [self.primary_action_buttons_row.append(el) for el in [self.secondary_action_button, self.primary_action_button]]
        [action_buttons_row.append(el) for el in [self.primary_action_buttons_row, self.update_action_button]]

        [self.details_row.append(el) for el in [self.icon_slot, title_col, self.app_info_pills, action_buttons_row]]

        # row
        self.spinner_row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=20, margin_bottom=20)

        self.desc_row_spinner = Gtk.Spinner(spinning=True, visible=True)
        [self.spinner_row.append(el) for el in [self.desc_row_spinner]]

        # row
        self.third_row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.extra_data = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=self.EXTRA_DATA_SPACING)
        self.third_row.append(self.extra_data)

        [self.main_box.append(el) for el in [self.details_row, self.spinner_row, self.third_row]]

        clamp = Adw.Clamp(child=self.main_box, maximum_size=600, margin_top=10, margin_bottom=20)

        # Window top banner
        self.window_banner = Adw.Banner(use_markup=True)
        self.window_banner.connect('button-clicked', self.after_trust_buttons_interaction)

        container_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        [container_box.append(el) for el in [self.window_banner, clamp]]

        self.env_variables_widgets = []
        self.env_variables_group_container = None
        self.save_vars_btn: Optional[Gtk.Button] = None
        self.command_line_arguments_row = None

        # Update url entry
        self.update_manager: Optional[UpdateManager] = None
        self.update_url_group: Optional[Adw.PreferencesGroup] = None
        self.update_url_row: Optional[AdwEntryRowDefault] = None
        self.update_url_save_btn: Optional[Gtk.Button] = None
        self.update_url_source: Optional[Adw.ComboRow] = None
        self.update_url_form_rows: list = []
        self.update_url_group: Optional[Adw.PreferenciesGroup] = None

        self.set_child(container_box)

    def set_app_list_element(self, el: AppImageListElement):
        self.app_list_element = el
        self.update_manager = None
        self.update_url_group = None
        self.provider = appimage_provider
        self.update_action_button.set_visible(False)

        self.before_load()
        self.load(self.app_list_element)

    def set_from_local_file(self, file: Gio.File, downloaded=False):
        if appimage_provider.can_install_file(file):
            list_element = appimage_provider.create_list_element_from_file(file)
            if downloaded and list_element.installed_status == InstalledStatus.NOT_INSTALLED:
                # The optional appimage-extract fallback executes the file.
                # Require explicit trust before attempting metadata extraction.
                list_element.trusted = False
                list_element.name = _('Downloaded AppImage')
            self.set_app_list_element(list_element)
            return True

        logging.warn('Trying to open an unsupported file')
        return False

    @idle
    def complete_load(self, el, generation, hashes):
        if el is not self.app_list_element:
            return

        icon = self.provider.get_icon(el) if el.trusted else Gtk.Image(icon_name='application-x-executable-symbolic')

        if self.icon_slot:
            self.details_row.remove(self.icon_slot)

        self.icon_slot = icon
        icon.set_pixel_size(128)

        self.details_row.prepend(self.icon_slot)
        self.title.set_label(self.app_list_element.name)

        self.app_subtitle.set_text(self.app_list_element.description)
        self.app_subtitle.set_visible(
            len(self.app_list_element.description.strip()) > 0
        )

        self.app_info_pills.remove_all()

        if self.app_list_element.version:
            t1 = Adw.Toggle(label=self.app_list_element.version)
            self.app_info_pills.add(t1)

        t2 = Adw.Toggle(label=gnu_naturalsize(self.app_list_element.size))
        self.app_info_pills.add(t2)

        if generation:
            t3 = Adw.Toggle(label=f'{self.provider.name} Type. {generation}')
            self.app_info_pills.add(t3)

        self.app_info_pills.set_active(0)
        self.app_info_pills.set_visible(not self.minimal_ui)

        if self.extra_data:
            self.third_row.remove(self.extra_data)

        self.extra_data = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=self.EXTRA_DATA_SPACING)
        self.third_row.append(self.extra_data)

        self.install_button_label_info = None

        # Load the boxed list with additional information
        gtk_list = Gtk.ListBox(css_classes=['boxed-list'])

        # The path of the executable
        gtk_list.append(self.create_exec_path_row())

        # Hashes
        if self.app_list_element.installed_status is not InstalledStatus.INSTALLED:
            gtk_list.append(self.create_app_hash_row(hashes))
        
        self.update_installation_status()

        self.secondary_action_button.set_visible(True)
        self.primary_action_button.set_visible(True)
        self.title.set_visible(True)

        system_arch = platform.machine()

        if self.app_list_element.installed_status is InstalledStatus.INSTALLED:
            # Exec arguments
            self.command_line_arguments_row = self.create_show_exec_args_row()
            gtk_list.append(self.command_line_arguments_row)

            self.primary_action_buttons_row.set_orientation(Gtk.Orientation.HORIZONTAL)

            # A custom link to a website
            gtk_list.append(self.create_edit_custom_website_row())

            # Reload metadata row
            reload_data_listbox = Gtk.ListBox(css_classes=['boxed-list'])
            reload_data_listbox.append(self.create_reload_metadata_row())
            self.extra_data.prepend(reload_data_listbox)

            # Show or hide window banner
            if system_arch and system_arch != self.app_list_element.architecture:
                self.show_invalid_arch_banner()
            elif self.app_list_element.external_folder:
                self.window_banner.set_revealed(True)
                self.window_banner.set_button_label(None)
                self.window_banner.set_title(_('This app is located outside the default folder\n<small>You can hide external apps in the settings</small>'))
            else:
                self.window_banner.set_revealed(False)
        else:
            self.primary_action_buttons_row.set_orientation(Gtk.Orientation.VERTICAL)

            if self.app_list_element.trusted:
                if system_arch and system_arch != self.app_list_element.architecture:
                    self.show_invalid_arch_banner()
                else:
                    self.window_banner.set_revealed(False)
            else:
                self.window_banner.set_revealed(True)
                self.window_banner.set_title(_('Please, verify the source of this app before opening it'))
                self.window_banner.set_button_label(_('Unlock'))
                self.secondary_action_button.set_sensitive(False)
                self.primary_action_button.set_sensitive(False)

        self.extra_data.append(gtk_list)

        if self.app_list_element.installed_status is InstalledStatus.INSTALLED:
            self.update_url_group = self.create_edit_update_url_row()
            self.extra_data.append(self.update_url_group)

            edit_env_vars_widget = self.create_edit_env_vars_row()
            self.extra_data.append(edit_env_vars_widget)
            self.set_update_information()

        self.show_row_spinner(False)

    @_async
    def load(self, el):
        try:
            generation = self.provider.get_appimage_type(el)
            hashes = {}
            if el.trusted:
                self.provider.refresh_arch(el)
                if el.installed_status is not InstalledStatus.INSTALLED:
                    self.provider.refresh_data(el)

            if el.installed_status is not InstalledStatus.INSTALLED:
                # Read large AppImages once, off the GTK thread.
                digests = {name: hashlib.new(name) for name in ('md5', 'sha1', 'sha256')}
                with open(el.file_path, 'rb') as file:
                    for chunk in iter(lambda: file.read(1024 * 1024), b''):
                        for digest in digests.values():
                            digest.update(chunk)
                hashes = {name: digest.hexdigest() for name, digest in digests.items()}

            self.complete_load(el, generation, hashes)
        except Exception as error:
            self.load_failed(el, error)

    @idle
    def load_failed(self, el, error):
        if el is self.app_list_element:
            self.handle_exception(error)
            self.emit('uninstalled-app', self)

    def before_load(self):
        self.show_row_spinner(True)
        self.title.set_visible(False)
        self.app_subtitle.set_visible(False)
        self.secondary_action_button.set_visible(False)
        self.primary_action_button.set_visible(False)
        self.window_banner.set_revealed(False)
        self.app_info_pills.set_visible(False)

        if self.icon_slot:
            self.details_row.remove(self.icon_slot)
            self.icon_slot = None

        if self.extra_data:
            self.third_row.remove(self.extra_data)
            self.extra_data = None

    def set_minimal_ui(self, enabled=True):
        self.minimal_ui = enabled
        self.third_row.set_visible(not enabled)
        self.app_info_pills.set_visible(not enabled)

        if enabled:
            self.primary_action_buttons_row.set_orientation(Gtk.Orientation.VERTICAL)
            self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.NEVER)
        else:
            self.primary_action_buttons_row.set_orientation(Gtk.Orientation.HORIZONTAL)
            self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

    @_async
    def install_file(self, el: AppImageListElement):
        try:
            self.provider.install_file(el)
            self.on_installation_ended(el, None)
        except Exception as error:
            self.on_installation_ended(el, error)

    @idle
    def on_installation_ended(self, el, error):
        self.installing = None
        if error and el.installed_status is InstalledStatus.INSTALLING:
            el.set_installed_status(InstalledStatus.ERROR)
        if el is self.app_list_element:
            if error:
                self.load_failed(el, error)
            else:
                self.set_app_list_element(el)
        self.emit('installation-ended', el)

    def handle_exception(self, e: Exception):
        if isinstance(e, InternalError):
            show_message_dialog(e.message, markup=True)
        else:
            logging.error('AppImage operation failed', exc_info=e)
            show_message_dialog(_('Could not process this AppImage. Check the log for details.'))

    def on_conflict_modal_close(self, widget, data: str):
        if data == 'cancel':
            self.app_list_element.update_logic = None
            return

        self.app_list_element.update_logic = AppImageUpdateLogic[data]
        self.on_primary_action_button_clicked()

    def on_primary_action_button_clicked(self, button: Optional[Gtk.Button] = None):
        if self.app_list_element.installed_status == InstalledStatus.INSTALLED:
            self.show_remove_confirm_dialog(self.app_list_element)
        elif self.app_list_element.installed_status == InstalledStatus.NOT_INSTALLED:
            if self.provider.is_updatable(self.app_list_element) and not self.app_list_element.update_logic:
                confirm_modal = AppDetailsConflictModal(app_name=self.app_list_element.name)

                confirm_modal.modal.connect('response', self.on_conflict_modal_close)
                confirm_modal.modal.present()
                return

            self.app_list_element.set_installed_status(InstalledStatus.INSTALLING)

            if self.app_list_element.trusted:
                self.update_installation_status()

                if self.app_list_element.update_logic and (self.app_list_element.update_logic == AppImageUpdateLogic.REPLACE):
                    old_version = next(
                        filter(lambda old_v: (old_v.name == self.app_list_element.name), self.provider.list_installed()), 
                        None
                    )

                    if old_version and self.queue.active_job(old_version.file_path):
                        self.app_list_element.set_installed_status(InstalledStatus.NOT_INSTALLED)
                        self.app_list_element.update_logic = None
                        self.update_installation_status()
                        self.show_update_error_dialog(_('An update is already in progress for this app.'))
                        return
                    self.app_list_element.updating_from = old_version

                self.installing = self.app_list_element
                self.install_file(self.app_list_element)

        self.update_installation_status()

    def on_secondary_action_button_clicked(self, button: Gtk.Button):
        job = self.queue.active_job(self.app_list_element.file_path)
        if job:
            self.queue.cancel(job)
            return

        if self.app_list_element.installed_status in [InstalledStatus.INSTALLED, InstalledStatus.NOT_INSTALLED]:
            is_terminal = self.app_list_element.desktop_entry and self.app_list_element.desktop_entry.getTerminal()
            if self.app_list_element.trusted and (not is_terminal):
                try:
                    self.app_list_element.set_trusted()
                    
                    pre_launch_label = self.secondary_action_button.get_label()
                    self.secondary_action_button.set_label(_('Launching...'))
                    self.secondary_action_button.set_sensitive(False)

                    try:
                        self.provider.run(self.app_list_element)
                    except Exception as e:
                        traceback.print_exc()
                        self.handle_exception(e)

                    GLib.timeout_add_seconds(3, self.restore_launch_button, self.app_list_element, pre_launch_label)

                except Exception as e:
                    logging.error(str(e))

    def on_remove_app_clicked(self, dialog, response, el, permanent):
        if (response != 'remove' or el is not self.app_list_element
                or el.installed_status is not InstalledStatus.INSTALLED or self.queue.active_job(el.file_path)):
            return
        el.set_installed_status(InstalledStatus.UNINSTALLING)
        self.update_installation_status()
        try:
            self.provider.uninstall(el, force_delete=permanent)
        except TrashUnavailable:
            el.set_installed_status(InstalledStatus.INSTALLED)
            self.update_installation_status()
            self.show_remove_confirm_dialog(el, permanent=True)
        except Exception as error:
            el.set_installed_status(InstalledStatus.INSTALLED)
            self.update_installation_status()
            self.handle_exception(error)
        else:
            self.emit('uninstalled-app', self)

    def update_action_button_clicked(self, button):
        if self.update_manager and button.get_sensitive() and button.get_visible():
            self.queue.enqueue([self.update_manager])

    def on_job_changed(self, queue, job):
        el = self.app_list_element
        if not el or el.file_path != job.app.file_path:
            return

        if job.active:
            self.show_update_job(job)
        else:
            self.set_app_list_element(job.result or el)

    def show_update_job(self, job):
        if self.extra_data:
            self.extra_data.set_sensitive(False)
        self.primary_action_button.set_sensitive(False)
        self.secondary_action_button.set_label(self.CANCEL_UPDATE)
        self.secondary_action_button.set_sensitive(job.cancellable)
        self.update_action_button.set_visible(True)
        self.update_action_button.set_label(job.label)
        self.update_action_button.set_sensitive(False)

    @idle
    def show_update_error_dialog(self, msg: str):
        logging.error(msg)
        dialog = Adw.MessageDialog(
            transient_for=get_application_window(),
            heading=_('Update error'),
            body=msg
        )

        dialog.add_response('okay', _('Close'))
        dialog.present()

    @idle
    def show_remove_confirm_dialog(self, el, permanent=False):
        if el is not self.app_list_element:
            return
        dialog = Adw.MessageDialog(
            transient_for=get_application_window(),
            heading=_('Permanently delete this AppImage?') if permanent else _('Move this AppImage to the trash?'),
            body=(_('The trash is unavailable. Deleting the file cannot be undone.') + '\n\n' if permanent else '')
                 + el.file_path,
        )

        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('remove', _('Delete permanently') if permanent else _('Move to trash'))
        dialog.set_response_appearance('remove', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response('cancel')
        dialog.set_default_response('cancel')
        dialog.connect('response', self.on_remove_app_clicked, el, permanent)

        dialog.present()

    @idle
    def set_all_btn_sensitivity(self, s: bool):
        self.primary_action_button.set_sensitive(s)
        self.secondary_action_button.set_sensitive(s)
        self.update_action_button.set_sensitive(s)

    def restore_launch_button(self, el, restore_as):
        if el is self.app_list_element and not self.queue.active_job(el.file_path):
            self.secondary_action_button.set_label(restore_as)
            self.secondary_action_button.set_sensitive(True)

    def update_status_callback(self, status: bool):
        if not status:
            self.app_list_element.set_installed_status(InstalledStatus.ERROR)

        self.update_installation_status()

    def update_installation_status(self):
        self.primary_action_button.set_css_classes(self.common_btn_css_classes)
        self.secondary_action_button.set_css_classes(self.common_btn_css_classes)
        self.source_selector.set_visible(False)

        self.primary_action_button.set_sensitive(True)
        self.secondary_action_button.set_sensitive(True)

        if self.app_list_element.installed_status == InstalledStatus.INSTALLED:
            if self.app_list_element.desktop_entry and self.app_list_element.desktop_entry.getTerminal():
                self.secondary_action_button.set_label(_('This app runs in the terminal'))
            else:
                self.secondary_action_button.set_label(_('Launch'))

            self.primary_action_button.set_label(_('Remove'))
            self.primary_action_button.set_css_classes([*self.common_btn_css_classes, 'destructive-action'])

        elif self.app_list_element.installed_status == InstalledStatus.UNINSTALLING:
            self.primary_action_button.set_label(_('Uninstalling...'))
            self.primary_action_button.set_sensitive(False)

        elif self.app_list_element.installed_status == InstalledStatus.INSTALLING:
            self.primary_action_button.set_label(_('Installing...'))
            self.primary_action_button.set_sensitive(False)

        elif self.app_list_element.installed_status == InstalledStatus.NOT_INSTALLED:
            if not self.app_list_element.desktop_entry:
                self.secondary_action_button.set_label(_('Launch'))
            else:
                if self.app_list_element.desktop_entry.getTerminal():
                    self.secondary_action_button.set_label(_('This app runs in the terminal'))
                    self.secondary_action_button.set_sensitive(False)
                else:
                    self.secondary_action_button.set_label(_('Launch'))

            self.primary_action_button.set_label(_('Move to the app menu'))
            self.primary_action_button.set_css_classes([*self.common_btn_css_classes, 'suggested-action'])

        elif self.app_list_element.installed_status == InstalledStatus.UPDATE_AVAILABLE:
            pass
        elif self.app_list_element.installed_status == InstalledStatus.PREPARING_UPDATE or \
            self.app_list_element.installed_status == InstalledStatus.UPDATING:
            self.primary_action_button.set_sensitive(False)
            self.secondary_action_button.set_label(self.CANCEL_UPDATE)
            self.secondary_action_button.set_sensitive(self.app_list_element.installed_status == InstalledStatus.UPDATING)
            self.secondary_action_button.set_css_classes([*self.common_btn_css_classes])
            self.update_action_button.set_sensitive(False)
        elif self.app_list_element.installed_status == InstalledStatus.ERROR:
            self.primary_action_button.set_label(_('Error'))
            self.primary_action_button.set_css_classes([*self.common_btn_css_classes, 'destructive-action'])

    def provider_refresh_installed_status(self, status: Optional[InstalledStatus] = None):
        if status:
            self.app_list_element.installed_status = status

        self.update_installation_status()

    def show_invalid_arch_banner(self):
        self.window_banner.set_revealed(True)
        self.window_banner.set_title(_('This app might not be compatible with your system architecture'))
        self.window_banner.set_button_label('')

    @idle
    def show_row_spinner(self, status: bool):
        self.desc_row_spinner.set_visible(status)
        self.desc_row_spinner.set_spinning(status)

    def after_trust_buttons_interaction(self, widget: Adw.Banner):
        if not self.app_list_element:
            return
        
        self.app_list_element.trusted = True
        widget.set_revealed(False)

        self.before_load()
        self.load(self.app_list_element)

    @debounce(0.5)
    @idle
    def on_web_browser_input_apply(self, widget, el):
        app_conf = el.get_config()

        text = widget.get_text().strip()

        widget.remove_css_class('error')
        if text and (not url_is_valid(text)):
            return widget.add_css_class('error')

        if text:
            widget.add_css_class('success')
        else:
            widget.remove_css_class('success')
            widget.remove_css_class('error')

        app_conf['website'] = text
        Config.set_app_config(el, app_conf)

    def check_updates(self):
        self.update_action_button.set_visible(True)
        self.update_action_button.set_label(self.UPDATE_FETCHING)
        self.update_action_button.set_sensitive(False)
        self.check_id = object()
        self._check_updates(self.update_manager, self.check_id)

    @_async
    def _check_updates(self, manager, check_id):
        try:
            self._checked(manager, check_id, manager.is_update_available(), None)
        except GithubRateLimitError as error:
            self._checked(manager, check_id, False, error)
        except Exception as error:
            logging.exception('Update check failed for %s', manager.el.name)
            self._checked(manager, check_id, False, error)

    @idle
    def _checked(self, manager, check_id, available, error):
        # The details page may have been reused while the request was in flight.
        if check_id is not self.check_id or manager is not self.update_manager or self.queue.active_job(manager.el.file_path):
            return

        manager.el.is_updatable_from_url = available
        self.emit('update-checked', manager, available, error)
        if isinstance(error, GithubRateLimitError):
            label = str(error)
        elif error:
            self.show_update_error_dialog(str(error))
            label = _('Update check failed')
        elif available:
            label = self.UPDATE_BTN_LABEL
        elif available is None:
            label = self.UPDATE_NO_MATCH_BTN_LABEL
        else:
            label = self.UPDATE_NOT_AVAIL_BTN_LABEL

        self.update_action_button.set_label(label)
        self.update_action_button.set_sensitive(bool(available))

    def set_update_information(self):
        job = self.queue.active_job(self.app_list_element.file_path)
        if job:
            self.show_update_job(job)
            return

        self.check_id = None
        self.update_action_button.set_visible(False)
        self.update_manager = None
        self.on_app_update_url_reset(self.update_url_save_btn)
        self.update_url_save_btn.set_sensitive(False)
        for r in self.update_url_form_rows:
            self.update_url_group.remove(r)
        self.update_url_form_rows = []
        self.update_url_group.set_description(self.UPDATE_INFO_NOT_EMBEDDED)

        selected = self.update_url_source.get_selected()
        saved = Config.get_app_update_config(self.app_list_element).get('manager')
        if selected:
            model = UpdateManagerChecker.get_models()[selected - 1]
            self.update_manager = model(el=self.app_list_element, embedded=False)
        elif saved:
            # Browsing the selector must never erase the current update source.
            self.update_url_group.set_description(_('Save to remove the custom source and use the app’s default.'))
            self.update_url_save_btn.set_sensitive(True)
            return
        else:
            self.update_manager = UpdateManagerChecker.check_url_for_app(el=self.app_list_element)

        if self.update_manager:
            rows = self.update_manager.load_form_rows()

            for r in rows:
                if isinstance(r, Adw.SwitchRow):
                    r.connect('notify::active', self.on_update_form_rows_change)
                elif isinstance(r, Adw.EntryRow):
                    r.connect('changed', self.on_update_form_rows_change)
                    
                self.update_url_form_rows.append(r)
                self.update_url_group.add(r)

            if self.update_manager.embedded:
                desc = self.UPDATE_INFO_EMBEDDED + f' ({self.update_manager.label})'
                self.update_url_group.set_description(desc)
            else:
                self.update_url_group.set_description(self.UPDATE_INFO_NOT_EMBEDDED)

            self.update_url_save_btn.set_sensitive(False)
            # A newly selected provider has no saved settings yet. Checking
            # it with the previous provider's fields can give a false result.
            if self.update_manager.embedded or self.update_manager.name == saved:
                self.check_updates()

    def on_update_form_rows_change(self, *args):
        self.check_id = None
        self.update_action_button.set_visible(False)
        self.on_app_update_url_reset(self.update_url_save_btn)
        self.update_url_save_btn.set_sensitive(True)

    def on_app_update_url_reset(self, button):
        if button is not self.update_url_save_btn or not button.has_css_class('success'):
            return
        button.remove_css_class('success')
        button.set_child(Adw.ButtonContent(icon_name='gearlever-check-plain-symbolic', label=self.BTN_SAVE))

    def on_app_update_url_apply(self, button):
        if button is not self.update_url_save_btn or not button.is_sensitive():
            return
        if self.update_url_source.get_selected() == 0:
            Config.delete_app_update_config(self.app_list_element)
            self.emit('update-invalidated', self.app_list_element.file_path)
            self.set_update_information()
            return
        manager = self.update_manager
        if not manager:
            return

        try:
            form_config = manager.get_config_from_form()
            manager.validate_config(form_config)
        except Exception as error:
            self.show_update_error_dialog(str(error))
            return

        if not manager.embedded:
            Config.set_app_update_config(manager.el, manager, form_config)
            self.emit('update-invalidated', manager.el.file_path)

        button.set_sensitive(False)
        button.add_css_class('success')
        button.set_label(self.BTN_SAVED)
        self.check_updates()
        GLib.timeout_add_seconds(2, self.on_app_update_url_reset, button)

    def on_env_var_value_changed(self, widget, key_widget, value_widget):
        key = key_widget.get_text()
        value_widget.set_sensitive(len(key) > 0)
        key_widget.remove_css_class('error')

        if not key:
            return
        
        counts = 0
        for kv_widgets in self.env_variables_widgets:
            k, v = kv_widgets
            
            if k.get_text() == key_widget.get_text():
                counts += 1

        if counts > 1:
            key_widget.add_css_class('error')
        
        value_widget.set_sensitive(counts == 1)
        self.save_vars_btn.set_sensitive(counts == 1)

    def on_save_env_vars_clicked(self, widget):
        widget.set_sensitive(False)
        self.update_env_variables()
        self.provider.update_desktop_file(self.app_list_element)

    def on_delete_env_var_clicked(self, widget, key_widget, value_widget, listbox):
        for i, kv_widgets in enumerate(self.env_variables_widgets):
            k, v = kv_widgets
            
            if k.get_text() == key_widget.get_text():
                self.env_variables_widgets.pop(i)
                break

        self.update_env_variables()
        self.provider.update_desktop_file(self.app_list_element)

        if self.env_variables_group_container:
            self.env_variables_group_container.remove(listbox)

    @debounce(0.5)
    @idle
    def on_cmd_arguments_changed(self, widget, el):
        text = widget.get_text().strip()
        text = text.replace('\n', '')
        widget.remove_css_class('error')

        el.exec_arguments = text

        try:
            self.provider.update_desktop_file(el)
        except:
            widget.add_css_class('error')

    # Returns the configuration from the json for this specific app
    def get_config_for_app(self) -> dict:
        return self.app_list_element.get_config()

    def on_web_browser_open_btn_clicked(self, widget):
        app_config = self.get_config_for_app()

        if ('website' in app_config) and url_is_valid(app_config['website']):
            launcher = Gtk.UriLauncher.new(app_config['website'])
            launcher.launch()

    def on_update_url_info_btn_clicked(self, widget):
        url = 'https://gearlever.mijorus.it/docs/overview/'
        launcher = Gtk.UriLauncher.new(url)
        launcher.launch()

    def on_refresh_metadata_btn_clicked(self, widget):
        self.show_row_spinner(True)
        widget.set_sensitive(False)
        self._refresh_metadata(self.app_list_element)

    @_async
    def _refresh_metadata(self, el):
        try:
            self.provider.reload_metadata(el)
            self.provider.refresh_data(el)
            self.load(el)
        except Exception as error:
            self.load_failed(el, error)

    def on_open_folder_clicked(self, widget):
        path = Gio.File.new_for_path(os.path.dirname(self.app_list_element.file_path))
        launcher = Gtk.FileLauncher.new(path)
        launcher.launch()

    def update_env_variables(self):
        self.app_list_element.env_variables = []
        for kv_widgets in self.env_variables_widgets:
            k, v = kv_widgets

            if k.has_css_class('error') or v.has_css_class('error'):
                continue

            key = k.get_text().strip()
            value = v.get_text().strip()

            if key:
                self.app_list_element.env_variables.append(f'{key}={value}')

    def on_create_edit_row_btn_clicked(self, w):
        edit_form = self.create_edit_env_var_form()
        self.env_variables_group_container.append(edit_form)

    # Create widgets methods

    def create_edit_custom_website_row(self) -> Adw.EntryRow:
        app_config = self.get_config_for_app()

        title =  _('Add a website')
        text = ''

        if 'website' in app_config:
            title = _('Website')
            text = app_config['website']

        row = Adw.EntryRow(
            title=title,
            selectable=False,
            text=text
        )

        row_img = Gtk.Image(icon_name='gl-earth', pixel_size=self.ACTION_ROW_ICON_SIZE)
        row_btn = Gtk.Button(
            icon_name='gl-arrow2-top-right-symbolic', 
            valign=Gtk.Align.CENTER, 
            tooltip_text=_('Open URL'),
        )
        
        row_btn.connect('clicked', self.on_web_browser_open_btn_clicked)

        row.connect('changed', self.on_web_browser_input_apply, self.app_list_element)
        row.add_prefix(row_img)
        row.add_suffix(row_btn)

        return row

    def create_edit_update_url_row(self) -> Adw.EntryRow:
        app_config = Config.get_app_update_config(self.app_list_element)

        row_btn = Gtk.Button(
            icon_name='gl-info-symbolic', 
            valign=Gtk.Align.CENTER, 
            tooltip_text=_('Open Gear Lever’s update documentation'),
        )

        row_btn.connect('clicked', self.on_update_url_info_btn_clicked)

        save_btn_content = Adw.ButtonContent(
            icon_name='gearlever-check-plain-symbolic',
            label=_(self.BTN_SAVE),
        )

        self.update_url_save_btn = Gtk.Button(child=save_btn_content, sensitive=False,
                                        css_classes=['suggested-action'])

        self.update_url_save_btn.connect('clicked', self.on_app_update_url_apply)

        btn_container = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5, 
                                valign=Gtk.Align.CENTER)

        btn_container.append(row_btn)
        btn_container.append(self.update_url_save_btn)

        group = Adw.PreferencesGroup(
            title=_('Update management'),
            description=self.UPDATE_INFO_NOT_EMBEDDED,
            header_suffix=btn_container,
        )

        combo_model = Gtk.StringList()

        combo_model.append(_('Default'))

        selected_model_name = app_config.get('manager', None)
        selected_model: Optional[UpdateManager] = None

        self.update_url_source = Adw.ComboRow(
            title=_('Source'),
            subtitle=_('Select the source type'),
            model=combo_model
        )

        available_models = UpdateManagerChecker.get_models()

        for i, m in enumerate(available_models):
            combo_model.append(m.label)

            if selected_model_name == m.name:
                selected_model = m
                self.update_url_source.set_selected(i + 1)

        if not selected_model:
            self.update_url_source.set_selected(0)

        self.update_url_source.connect('notify::selected', lambda *args: self.set_update_information())
        self.update_url_form_rows = []

        group.add(self.update_url_source)

        return group

    def create_reload_metadata_row(self) -> Adw.EntryRow:
        row = Adw.ActionRow(selectable=False, activatable=True,
            title=(_('Reload metadata')), 
            subtitle=_('Update information like icon, version and description.\nUseful if the app updated itself.')
        )

        row_img = Gtk.Image(icon_name='gl-refresh', pixel_size=self.ACTION_ROW_ICON_SIZE)

        row.add_prefix(row_img)
        row.connect('activated', self.on_refresh_metadata_btn_clicked)

        return row

    def create_show_exec_args_row(self) -> Adw.ActionRow:
        row = Adw.EntryRow(
            title=(_('Command line arguments')),
            selectable=False,
            text=self.app_list_element.exec_arguments
        )

        row_img = Gtk.Image(icon_name='gearlever-cmd-args', pixel_size=self.ACTION_ROW_ICON_SIZE)
        row.connect('changed', self.on_cmd_arguments_changed, self.app_list_element)
        row.add_prefix(row_img)

        return row

    def create_app_hash_row(self, hashes) -> Adw.ActionRow:
        row = Adw.ActionRow(
            subtitle='\n'.join(f'{name}: {value}' for name, value in hashes.items()),
            title=_('Hash'),
            selectable=True
        )

        row_img = Gtk.Image(icon_name='gl-hash-symbolic', pixel_size=self.ACTION_ROW_ICON_SIZE)
        row.add_prefix(row_img)

        return row
    
    def create_exec_path_row(self) -> Adw.ActionRow:
        row = Adw.ActionRow(title=_('Path'), subtitle=self.app_list_element.file_path, subtitle_selectable=True, selectable=False)
        row_img = Gtk.Image(icon_name='gearlever-file-manager-symbolic', pixel_size=self.ACTION_ROW_ICON_SIZE)
        row_btn = Gtk.Button(icon_name='gl-arrow2-top-right-symbolic', valign=Gtk.Align.CENTER, tooltip_text=_('Open Folder'))
        row_btn.connect('clicked', self.on_open_folder_clicked)
        row.add_prefix(row_img)
        row.add_suffix(row_btn)

        return row

    def create_package_info_row(self, gen) -> Adw.ActionRow:
        row = Adw.ActionRow(
            subtitle=f'{self.provider.name.capitalize()} Type. {gen}', 
            title=_('Package type'),
            selectable=False
        )

        row_img = Gtk.Image(resource=self.provider.icon, pixel_size=self.ACTION_ROW_ICON_SIZE)
        row.add_prefix(row_img)

        return row
    
    def create_edit_env_var_form(self, key='', value=''):
        listbox = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            halign=Gtk.Align.CENTER,
            spacing=10,
            margin_top=self.EXTRA_DATA_SPACING / 2,
            margin_bottom=self.EXTRA_DATA_SPACING / 2,
        )

        row_key = Gtk.Entry(placeholder_text=_('Key'), text=key, hexpand=True)
        row_value = Gtk.Entry(placeholder_text=_('Value'), text=value, hexpand=True, sensitive=(len(key) > 0))
        delete_btn = Gtk.Button(icon_name='gl-user-trash-symbolic', css_classes=['destructive-action'])

        row_key.connect('changed', self.on_env_var_value_changed, row_key, row_value)
        row_value.connect('changed', self.on_env_var_value_changed, row_key, row_value)
        delete_btn.connect('clicked', self.on_delete_env_var_clicked, row_key, row_value, listbox)

        listbox.append(row_key)
        listbox.append(Gtk.Label.new('='))
        listbox.append(row_value)
        listbox.append(delete_btn)

        self.env_variables_widgets.append([row_key, row_value])

        return listbox
    
    def create_edit_env_vars_row(self) -> Adw.PreferencesGroup:
        add_btn_content = Adw.ButtonContent(
            icon_name='gl-plus-symbolic',
        )

        save_btn_content = Adw.ButtonContent(
            icon_name='gearlever-check-plain-symbolic',
            label=_(self.BTN_SAVE)
        )

        add_item_btn = Gtk.Button(child=add_btn_content)
        self.save_vars_btn = Gtk.Button(child=save_btn_content, sensitive=False,
                                        css_classes=['suggested-action'])


        self.save_vars_btn.connect('clicked', self.on_save_env_vars_clicked)

        btn_container = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5, 
                                valign=Gtk.Align.CENTER)

        [btn_container.append(w) for w in [add_item_btn, self.save_vars_btn]]

        group = Adw.PreferencesGroup(
            title=_('Environment variables'),
            description=_('Add or customize environment for this application'),
            header_suffix=btn_container,
        )

        self.env_variables_group_container = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            css_classes=['card'],
            margin_top=self.EXTRA_DATA_SPACING / 2
        )

        group.add(self.env_variables_group_container)

        add_item_btn.connect('clicked', self.on_create_edit_row_btn_clicked)

        self.env_variables_widgets = []
        for kv in self.app_list_element.env_variables:
            k, v = kv.split('=', 1)

            row = self.create_edit_env_var_form(k, v)
            self.env_variables_group_container.append(row)

        return group
