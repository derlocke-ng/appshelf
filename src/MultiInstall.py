import logging
from gi.repository import Gtk, GObject, Adw, Gio

from .models.AppListElement import InstalledStatus
from .providers.AppImageProvider import AppImageListElement, AppImageUpdateLogic
from .providers.providers_list import appimage_provider
from .lib.async_utils import _async, idle
from .lib.utils import get_application_window
from .components.AppListBoxItem import AppListBoxItem

class MultiInstall(Gtk.ScrolledWindow):
    __gsignals__ = {
        "show-details": (GObject.SIGNAL_RUN_FIRST, GObject.TYPE_NONE, (object, )),
        "go-back": (GObject.SIGNAL_RUN_FIRST, GObject.TYPE_NONE, (bool, )),
        "installation-ended": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self) -> None:
        super().__init__()
        self.loading = False
        self.installing = False
        self.summary = ''
        self._batch = None
        self._failed = 0

        self.app_list: list[AppImageListElement] = []
        self.app_list_box_items: list[AppListBoxItem] = []
        self.app_list_box = Gtk.ListBox(css_classes=['boxed-list'])

        self.install_all_btn = Gtk.Button(
            css_classes=['suggested-action'], label=_('Move all to the app menu'), halign=Gtk.Align.CENTER)
        
        self.install_all_btn.connect('clicked', self.on_install_all_clicked)

        self.main_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, 
            margin_top=30, 
            margin_bottom=10, 
            margin_start=20, 
            margin_end=20,
            spacing=20
        )

        self.main_box.append(self.install_all_btn)
        self.progress_bar = Gtk.ProgressBar()
        self.status = Gtk.Label(wrap=True)
        self.main_box.append(self.progress_bar)
        self.main_box.append(self.status)
        self.main_box.append(self.app_list_box)
        self.set_child(Adw.Clamp(child=self.main_box))

    def set_from_local_files(self, files: list[Gio.File]):
        if self.installing or not files:
            return False

        self._batch = object()
        self._failed = 0
        self.summary = ''
        self.loading = True
        self.app_list_box.remove_all()
        self.app_list.clear()
        self.app_list_box_items.clear()
        self.install_all_btn.set_sensitive(False)
        self.app_list_box.set_sensitive(False)
        self.progress_bar.set_fraction(0)
        self.progress_bar.set_visible(True)
        self.status.set_label(_('Reading AppImages…'))
        self.status.set_visible(True)
        # A drag can include more than one Gio.File for the same path.
        self._load(self._batch, tuple({file.get_uri(): file for file in files}.values()))
        return True

    def cancel_loading(self):
        if self.loading:
            # A running extractor may finish later. Discard its result and
            # stop before processing any more files from the old selection.
            self._batch = None
            self.loading = False
            self.progress_bar.set_visible(False)
            self.status.set_label('')

    @_async
    def _load(self, batch, files):
        # Serial extraction limits disk usage and preserves the selection order.
        for index, file in enumerate(files, 1):
            if batch is not self._batch:
                return
            try:
                el = appimage_provider.create_list_element_from_file(file)
                if batch is not self._batch:
                    return
                if el.installed_status is InstalledStatus.NOT_INSTALLED:
                    appimage_provider.refresh_data(el)
                    if not el.desktop_entry:
                        raise ValueError(_('The AppImage does not contain a valid desktop entry'))
            except Exception as error:
                logging.exception('Could not read %s', file.get_basename())
                self._loaded(batch, index, len(files), file, None, str(error))
            else:
                self._loaded(batch, index, len(files), file, el, '')

    @idle
    def _loaded(self, batch, index, total, file, el, error):
        if batch is not self._batch:
            return
        if el is None:
            self._failed += 1
            row = Adw.ActionRow(title=file.get_basename(), subtitle=error or _('Could not read file'),
                                use_markup=False, css_classes=['error'])
        else:
            row = AppListBoxItem(el, show_details_btn=True)
            row.update_version.set_wrap(True)
            if el.installed_status is InstalledStatus.INSTALLED:
                row.update_version.set_label(_('Already installed'))
                row.set_opacity(0.6)
            try:
                # GTK images belong on the main thread. The worker has already
                # extracted the preview, so never start extraction here.
                if el.installed_status is InstalledStatus.INSTALLED:
                    row.set_icon(appimage_provider.get_icon(el))
                elif el.extracted and el.extracted.icon_file:
                    row.set_icon(Gtk.Image.new_from_file(el.extracted.icon_file.get_path()))
                else:
                    row.set_icon(Gtk.Image(icon_name='gl-application-x-executable-symbolic'))
            except Exception:
                logging.exception('Could not load the icon for %s', el.name)
            row.details_btn.connect('clicked', self.on_details_btn_clicked, el)
            self.app_list.append(el)
            self.app_list_box_items.append(row)

        self.app_list_box.append(row)
        self.progress_bar.set_fraction(index / total)
        if index == total:
            self.loading = False
            self.progress_bar.set_visible(False)
            self.refresh_selection()
            self.status.set_visible(bool(self._failed))
            if self._failed:
                self.status.set_label(_('Could not read {count} of {total} files').format(
                    count=self._failed, total=total))

    def refresh_selection(self, selected=None, installing=None):
        # A file can be installed from its own details while the rest wait.
        if self.loading or self.installing or self.summary:
            return
        self.app_list_box.set_sensitive(installing is None)
        self.install_all_btn.set_sensitive(installing is None and any(
            app.installed_status is InstalledStatus.NOT_INSTALLED for app in self.app_list))
        for row in self.app_list_box_items:
            if row._app is not selected:
                continue
            if selected is installing:
                row.update_version.set_label(_('Installing…'))
            elif selected.installed_status is InstalledStatus.INSTALLED:
                row.update_version.set_label(_('Installed'))
            elif selected.installed_status is InstalledStatus.ERROR:
                row.update_version.set_label(_('Installation failed'))

    def show_confirmation_dialog(self):
        dialog = Adw.MessageDialog(
            transient_for=get_application_window(),
            heading=_('Do you really want to move all the apps to the menu?')
        )

        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('confirm', _('Proceed'))
        dialog.set_response_appearance('confirm', Adw.ResponseAppearance.SUGGESTED)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        checkbox = Gtk.CheckButton.new_with_label(_('I have verified the source of the apps'))
        checkbox.set_halign(Gtk.Align.CENTER)

        body.append(checkbox)
        dialog.set_extra_child(body)
        dialog.set_response_enabled('confirm', False)
        checkbox.connect('toggled', lambda box: dialog.set_response_enabled('confirm', box.get_active()))
        dialog.connect('response', self.on_dialog_response, checkbox, self._batch)

        dialog.present()

    def on_dialog_response(self, dialog, response, checkbox, batch):
        if (response != 'confirm' or not checkbox.get_active() or batch is not self._batch
                or not self.install_all_btn.get_sensitive()):
            return

        self._pending = [row for row in self.app_list_box_items
                         if row._app.installed_status is InstalledStatus.NOT_INSTALLED]
        if not self._pending:
            return
        self.installing = True
        self._installed = 0
        self.install_all_btn.set_sensitive(False)
        self.app_list_box.set_sensitive(False)
        self.progress_bar.set_fraction(0)
        self.progress_bar.set_visible(True)
        self.status.set_label(_('Installing…'))
        self.status.set_visible(True)
        self._install(tuple(row._app for row in self._pending))

    @_async
    def _install(self, apps):
        try:
            installed_names = {app.name for app in appimage_provider.list_installed()}
        except Exception:
            logging.exception('Could not check installed names before installation')
            installed_names = set()

        for index, el in enumerate(apps):
            name = el.name
            el.update_logic = AppImageUpdateLogic.KEEP if name in installed_names else None
            try:
                appimage_provider.install_file(el)
            except Exception as error:
                logging.exception('Could not install %s', el.name)
                self._finished_one(index, str(error) or _('Installation failed'))
            else:
                installed_names.add(name)
                self._finished_one(index, None)

    @idle
    def _finished_one(self, index, error):
        row = self._pending[index]
        if error:
            self._failed += 1
            if row._app.installed_status is InstalledStatus.INSTALLING:
                row._app.installed_status = InstalledStatus.ERROR
            row.update_version.add_css_class('error')
            row.update_version.set_label(_('Installation failed — {error}').format(error=error))
            row.details_btn.set_sensitive(False)
        else:
            self._installed += 1
            row.update_version.set_label(_('Installed'))

        self.progress_bar.set_fraction((index + 1) / len(self._pending))
        if index + 1 == len(self._pending):
            self.installing = False
            self._pending.clear()
            self.progress_bar.set_visible(False)
            self.app_list_box.set_sensitive(True)
            self.summary = _('{count} installed · {failed} failed').format(
                count=self._installed, failed=self._failed)
            self.status.set_label(self.summary)
            self.emit('installation-ended')
            if not self._failed:
                self.emit('go-back', True)

    def on_details_btn_clicked(self, widget: Gtk.Button, el: AppImageListElement):
        self.emit('show-details', el)

    def on_install_all_clicked(self, widget: Gtk.Button):
        self.show_confirmation_dialog()
