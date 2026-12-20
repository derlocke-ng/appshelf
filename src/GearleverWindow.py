# window.py
#
# Copyright 2022 Lorenzo Paderi
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.

import logging

from .lib.constants import RESOURCE_PATH
from .InstalledAppsList import InstalledAppsList
from .AppDetails import AppDetails
from .MultiInstall import MultiInstall
from .MultiUpdate import MultiUpdate
from .UpdateQueue import UpdateQueue
from .UrlImport import UrlImport
from .providers.providers_list import appimage_provider
from .providers.AppImageProvider import AppImageListElement
from .models.AppListElement import AppListElement
from .models.Settings import Settings
from .lib import utils

from gi.repository import Gtk, Adw, Gio, Gdk, GLib


class GearleverWindow(Adw.Window):
    def __init__(self, from_file=False, **kwargs):
        super().__init__(**kwargs)
        self.from_file = from_file
        self.selected_files_count = 0
        self.open_appimage_tooltip = _('Open a new AppImage')
        self.settings = Settings.settings

        # Create a container stack 
        self.container_stack = Adw.Leaflet(can_unfold=False, can_navigate_back=True, can_navigate_forward=False)

        # Create the "main_stack" widget we will be using in the Window
        self.app_lists_stack = Adw.ViewStack()

        self.titlebar = Adw.HeaderBar()
        self.view_title_widget = Adw.WindowTitle(title='AppShelf')
        self.open_appimage_button_child = Adw.ButtonContent(icon_name='gl-plus-symbolic', 
                                                            tooltip_text=self.open_appimage_tooltip, label=_('Open'))

        self.search_btn = Gtk.Button(child=Adw.ButtonContent(icon_name='gl-loupe-large'))
        self.search_btn.connect('clicked', self.on_trigger_search_mode)

        self.left_button = Gtk.Button(
            child=self.open_appimage_button_child
        )

        menu_obj = Gtk.Builder.new_from_resource(f'{RESOURCE_PATH}/gtk/main-menu.ui')
        self.menu_button = Gtk.MenuButton(icon_name='open-menu', menu_model=menu_obj.get_object('primary_menu'))

        self.url_import = UrlImport(self, self.on_url_downloaded)
        self.open_url_button = Gtk.Button(
            child=Adw.ButtonContent(icon_name='gl-earth', label=_('Open from URL')),
            tooltip_text=_('Download an AppImage from a direct link')
        )
        self.open_url_button.connect('clicked', lambda *_: self.url_import.present())

        self.titlebar.pack_start(self.left_button)
        self.titlebar.pack_start(self.open_url_button)
        self.titlebar.pack_end(self.menu_button)
        self.titlebar.pack_end(self.search_btn)
        
        self.titlebar.set_title_widget(self.view_title_widget)

        toolbar_view = Adw.ToolbarView()
        toolbar_view.add_top_bar(self.titlebar)

        self.set_title('AppShelf')
        self.set_default_size(700, 700)

        self.toast_overlay = Adw.ToastOverlay()
        self.update_queue = UpdateQueue()
        self.update_queue.connect('finished', self.on_updates_finished)

        # Create the "stack" widget for the "installed apps" view
        self.installed_stack = Gtk.Stack()
        self.app_details = AppDetails(self.update_queue)
        self.app_details.connect('uninstalled-app', self.on_uninstalled_app)
        self.app_details.connect('installation-ended', self.on_installation_ended)

        self.installed_apps_list = InstalledAppsList(self.update_queue)
        self.app_details.connect('update-invalidated', lambda _, path: self.installed_apps_list.invalidate(path))
        self.app_details.connect('update-checked', self.installed_apps_list.on_details_checked)
        self.installed_apps_list.refresh_list()
        self.installed_apps_list.connect('update-all', self.on_update_all_event)

        self.multi_install = MultiInstall()
        self.multi_install.connect('show-details', self.on_multi_install_show_details)
        self.multi_install.connect('go-back', self.on_batch_success)
        self.multi_install.connect('installation-ended', self.on_batch_ended)

        self.multi_update = MultiUpdate(self.update_queue)

        self.installed_stack.add_child(self.installed_apps_list)
        self.installed_stack.set_visible_child(self.installed_apps_list)
        
        # Add content to the main_stack
        utils.add_page_to_adw_stack(self.app_lists_stack, self.installed_stack, 
                                    'installed', 'Installed', 'gearlever-computer-symbolic' )

        self.container_stack.append(self.app_lists_stack)
        self.container_stack.append(self.app_details)
        self.container_stack.append(self.multi_install)
        self.container_stack.append(self.multi_update)

        # Show details of an installed app
        self.installed_apps_list.connect('selected-app', self.on_selected_installed_app)

        # left arrow click
        self.left_button.connect('clicked', self.on_left_button_clicked)
        # change visible child of the app list stack
        self.app_lists_stack.connect('notify::visible-child', self.on_app_lists_stack_change)
        # change visible child of the container stack
        self.container_stack.connect('notify::visible-child', self.on_container_stack_change)

        builder = Gtk.Builder.new_from_resource(f'{RESOURCE_PATH}/gtk/drag-drop.ui')
        self.drag_drop_ui = builder.get_object('drag-drop')

        self.drop_target_controller = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
        self.drop_target_controller.set_gtypes([Gdk.FileList])

        self.drop_target_controller.connect('drop', self.on_drop_event)
        self.drop_target_controller.connect('enter', self.on_drop_enter)
        self.drop_target_controller.connect('leave', self.on_drop_leave)
        self.visible_before_dragdrop_start = None

        self.container_stack.add_controller(self.drop_target_controller)
        self.container_stack.append(self.drag_drop_ui)

        self.connect('close-request', self.on_close_request)
        self.connect('notify::maximized', self.on_window_maximixed_changed)

        self.toast_overlay.set_child(self.container_stack)

        toolbar_view.set_content(self.toast_overlay)
        self.set_content(toolbar_view)

        if self.settings.get_boolean('is-maximized'):
            self.maximize()

    # Show app details
    def on_selected_installed_app(self, source: Gtk.Widget, list_element: AppListElement):
        self.selected_files_count = 0
        self.app_details.set_app_list_element(list_element)
        self.container_stack.set_transition_type(Adw.LeafletTransitionType.OVER)
        self.container_stack.set_visible_child(self.app_details)

    def on_url_downloaded(self, path: str) -> bool:
        self.selected_files_count = 1
        return self.on_selected_local_file([Gio.File.new_for_path(path)], downloaded=True)

    def on_selected_local_file(self, files: list[Gio.File], downloaded=False) -> bool:
        if self.multi_install.installing or self.app_details.installing:
            self.toast_overlay.add_toast(Adw.Toast(title=_('Finish the current installation before adding more apps.')))
            return False
        self.selected_files_count = len(files)
        if files:
            self.container_stack.set_transition_type(
                Adw.LeafletTransitionType.UNDER if self.from_file else Adw.LeafletTransitionType.OVER
            )

        if len(files) == 1 and self.app_details.set_from_local_file(files[0], downloaded=downloaded):
            self.container_stack.set_visible_child(self.app_details)

            if self.from_file:
                if self.settings.get_boolean('preview-minimal-ui'):
                    self.app_details.set_minimal_ui(True)
                    self.set_default_size(-1, -1)
                    self.set_resizable(False)

                # open the app with a minimal UI when opening a single file
                self.left_button.set_visible(False)
                self.menu_button.set_visible(False)

            return True

        elif len(files) > 1 and self.multi_install.set_from_local_files(files):
            self.container_stack.set_visible_child(self.multi_install)

            if self.from_file:
                # open the app with a minimal UI when opening a single file
                self.left_button.set_visible(False)
                self.menu_button.set_visible(False)

            return True

        utils.send_notification(
            Gio.Notification.new('Unsupported file type: AppShelf can\'t handle these types of files.')
        )

        return False

    def on_multi_install_show_details(self, source: MultiInstall, el: AppImageListElement):
        # Keep the original row's installation state when adding just one file.
        self.app_details.set_app_list_element(el)
        self.container_stack.set_visible_child(self.app_details)

    def on_batch_success(self, batch, success):
        if self.get_visible() and self.container_stack.get_visible_child() is batch:
            self.on_show_installed_list()

    def on_batch_ended(self, batch):
        self.open_url_button.set_sensitive(not self.app_details.installing)
        if not self.get_visible():
            utils.send_notification(Gio.Notification.new(batch.summary))
            if not self.update_queue.busy and not self.app_details.installing:
                self.close()
        elif self.container_stack.get_visible_child() is not batch:
            self.toast_overlay.add_toast(Adw.Toast(title=batch.summary))
            if self.container_stack.get_visible_child() is self.app_lists_stack:
                self.installed_apps_list.refresh_list()

    def on_show_installed_list(self, source: Gtk.Widget=None, data=None):
        self.container_stack.set_transition_type(Adw.LeafletTransitionType.OVER)

        # self.installed_apps_list.refresh_list()
        self.container_stack.set_visible_child(self.app_lists_stack)

    def on_left_button_clicked(self, *args):
        if self.app_lists_stack.get_visible_child() == self.installed_stack:
            container_visible = self.container_stack.get_visible_child()

            if container_visible == self.app_details:
                if self.selected_files_count > 1:
                    self.multi_install.refresh_selection(self.app_details.app_list_element, self.app_details.installing)
                    self.container_stack.set_visible_child(self.multi_install)

                else:
                    self.titlebar.set_title_widget(self.view_title_widget)
                    self.on_show_installed_list()

            elif container_visible == self.multi_install:
                self.titlebar.set_title_widget(self.view_title_widget)
                self.on_show_installed_list()

            elif container_visible == self.multi_update:
                self.titlebar.set_title_widget(self.view_title_widget)
                self.on_show_installed_list()

            elif container_visible == self.app_lists_stack:
                self.on_open_file_chooser()

    def on_app_lists_stack_change(self, widget, data):
        pass

    def on_update_all_event(self, widget, managers):
        if not self.update_queue.busy:
            self.update_queue.enqueue(managers)
        self.container_stack.set_visible_child(self.multi_update)

    def on_container_stack_change(self, widget, data):
        in_app_details = self.container_stack.get_visible_child() is self.app_details
        in_multi_install = self.container_stack.get_visible_child() is self.multi_install
        in_multi_update = self.container_stack.get_visible_child() is self.multi_update
        in_apps_list = self.container_stack.get_visible_child() is self.app_lists_stack

        self.open_url_button.set_visible(in_apps_list)
        if in_app_details or in_multi_install or in_multi_update:
            self.left_button.set_icon_name('gl-left-symbolic')
            self.left_button.set_tooltip_text(None)
            self.search_btn.set_visible(False)
        else:
            self.search_btn.set_visible(True)
            self.left_button.set_visible(True)
            self.left_button.set_child(self.open_appimage_button_child)

        if in_apps_list:
            self.multi_install.cancel_loading()
            self.app_details.app_list_element = None
            self.app_details.update_manager = None
            if not self.app_details.installing:
                self.url_import.cleanup()
            self.open_url_button.set_sensitive(not self.app_details.installing and not self.multi_install.installing)
            self.installed_apps_list.refresh_list()


    def on_drop_event(self, widget, value, x, y):
        if isinstance(value, Gdk.FileList):
            logging.debug('Opening file from drag and drop')
            self.selected_files_count = len(list(value))
            return self.on_selected_local_file(list(value))

        return False

    def on_drop_enter(self, widget, x, y):
        if self.multi_install.installing or self.app_details.installing:
            return Gdk.DragAction(0)
        self.container_stack.set_transition_type(Adw.LeafletTransitionType.UNDER)
        self.visible_before_dragdrop_start = self.container_stack.get_visible_child()
        self.container_stack.set_visible_child(self.drag_drop_ui)

        return Gdk.DragAction.COPY
    
    def on_drop_leave(self, widget):
        self.container_stack.set_transition_type(Adw.LeafletTransitionType.UNDER)

        if self.visible_before_dragdrop_start:
            self.container_stack.set_visible_child(self.visible_before_dragdrop_start)
        else:
            self.container_stack.set_visible_child(self.app_lists_stack)

        return Gdk.DragAction.COPY
    
    def on_uninstalled_app(self, widget, data):
        if self.from_file:
            return self.close()

        self.on_show_installed_list(widget, data)

    def on_installation_ended(self, widget, el):
        self.url_import.cleanup()
        if self.container_stack.get_visible_child() is self.multi_install:
            self.multi_install.refresh_selection(el)
        self.open_url_button.set_sensitive(not self.multi_install.installing)
        if not self.get_visible() and not self.update_queue.busy and not self.multi_install.installing:
            self.close()
        elif self.container_stack.get_visible_child() is self.app_lists_stack:
            self.installed_apps_list.refresh_list()

    def on_updates_finished(self, queue):
        if not self.get_visible():
            utils.send_notification(Gio.Notification.new(queue.summary))
            if not self.app_details.installing and not self.multi_install.installing:
                self.close()
        elif self.container_stack.get_visible_child() is not self.multi_update:
            toast = Adw.Toast(title=queue.summary, button_label=_('Details'), use_markup=False)
            toast.connect('button-clicked', lambda *_: self.container_stack.set_visible_child(self.multi_update))
            self.toast_overlay.add_toast(toast)

    def on_open_file_chooser_response(self, dialog, result):
        try:
            selected_files = dialog.open_multiple_finish(result)
            self.selected_files_count = len(list(selected_files))
        except Exception as e:
            logging.error(str(e))
            return

        if selected_files:
            self.on_selected_local_file(list(selected_files))

    def on_open_file_chooser(self):
        dialog = Gtk.FileDialog(title=_('Open a file'), modal=True)

        dialog.open_multiple(
            parent=self,
            cancellable=None,
            callback=self.on_open_file_chooser_response
        )

    def on_close_request(self, widget):
        self.url_import.cancel()
        self.multi_install.cancel_loading()
        if self.update_queue.busy or self.app_details.installing or self.multi_install.installing:
            # Keep the application and its temporary files alive until the last
            # job finishes. Activating AppShelf again presents this same window.
            self.set_visible(False)
            return True

        self.url_import.cleanup()
        appimage_provider.extraction_folder_cleanup()
        return False

    def on_window_maximixed_changed(self, *args):
        self.settings.set_boolean('is-maximized', self.is_maximized())

    def on_trigger_search_mode(self, *args):
        self.installed_apps_list.trigger_search_mode()
