from gi.repository import Gtk, Adw, GObject
from dataclasses import dataclass
from typing import List

import logging

from .providers.providers_list import appimage_provider
from .providers.AppImageProvider import AppImageListElement
from .models.AppListElement import InstalledStatus
from .components.FilterEntry import FilterEntry
from .components.CustomComponents import NoAppsFoundRow
from .components.AppListBoxItem import AppListBoxItem
from .preferences import Preferences
from .WelcomeScreen import WelcomeScreen
from .lib.utils import get_application_window
from .lib.async_utils import _async, idle
from .lib.constants import RESOURCE_PATH
from .models.GithubUpdater import GithubRateLimitError
from .models.UpdateManagerChecker import UpdateManagerChecker
from .models.Settings import Settings
from .UpdateQueue import UpdateQueue


@dataclass(frozen=True)
class _CheckFailure:
    el: AppImageListElement
    message: str
    rate_limited: bool = False


class InstalledAppsList(Gtk.ScrolledWindow):
    __gsignals__ = {
        "selected-app": (GObject.SIGNAL_RUN_FIRST, GObject.TYPE_NONE, (object, )),
        "update-all": (GObject.SIGNAL_RUN_FIRST, GObject.TYPE_NONE, (object, )),
    }

    CHECK_FOR_UPDATES_LABEL = _('Check for updates')
    NO_UPDATES_FOUND_LABEL = _('No updates found')
    CHECKING_FOR_UPDATES_LABEL = _('Checking updates...')
    CHECK_FAILED_LABEL = _('Some checks failed')
    UPDATE_ALL_LABEL = _('Update all')

    def __init__(self, queue: UpdateQueue):
        super().__init__()
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        clamp_size = 600

        self.container_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)

        self.queue = queue
        self.available = {}
        self.check_failures = {}
        self.checking = False
        self.invalidated = set()
        queue.connect('changed', self.on_job_changed)

        self.installed_apps_list_slot = Gtk.Box()
        self.installed_apps_list = Gtk.ListBox(css_classes=["boxed-list"])
        self.installed_apps_list.connect('row-activated', self.on_activated_row)

        self.installed_apps_list_slot.append(self.installed_apps_list)

        self.installed_apps_list_rows: List[AppListBoxItem] = []
        self.no_apps_found_row = NoAppsFoundRow(visible=False)

        # Create the filter search bar
        self.filter_query: str = ''
        self.filter_entry = FilterEntry(_('Filter installed applications'), capture=get_application_window(), maximum_size=clamp_size)
        self.filter_entry.search_entry.connect('search-changed', self.trigger_filter_list)
        # self.filter_entry.set_search_mode(True)

        # title row
        title_row = Gtk.Box(margin_bottom=15, spacing=10)
        title_row.append( Gtk.Label(
            label=_('Installed applications'), 
            css_classes=['title-2'],
            hexpand=True,
            halign=Gtk.Align.START,
        ))

        # fetch updates btn
        self.updates_btn = Gtk.Button(
            label=self.CHECK_FOR_UPDATES_LABEL,
        )

        self.update_all_btn = Gtk.Button(
            label=self.UPDATE_ALL_LABEL,
            visible=False,
            css_classes=['suggested-action']
        )

        self.updates_btn.connect('clicked', self.on_fetch_updates_btn_clicked)
        self.update_all_btn.connect('clicked', self.on_update_all_btn_clicked)
        title_row.append(self.updates_btn)
        title_row.append(self.update_all_btn)

        [self.main_box.append(el) for el in [title_row, self.installed_apps_list_slot]]

        clamp = Adw.Clamp(child=self.main_box, maximum_size=clamp_size, margin_top=20, margin_bottom=20)

        self.clamp_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        [self.clamp_container.append(el) for el in [self.filter_entry, clamp]]

        # empty list placeholder
        builder = Gtk.Builder.new_from_resource(f'{RESOURCE_PATH}/gtk/empty-list-placeholder.ui')
        self.placeholder = builder.get_object('target')
        builder.get_object('open-preferences').connect('clicked', self.open_preferences)
        builder.get_object('show-welcome-screen').connect('clicked', self.on_open_welcome_screen)

        self.container_stack.add_child(self.clamp_container)
        self.container_stack.add_child(self.placeholder)

        self.set_child(self.container_stack)
        Settings.settings.connect('changed::appimages-default-folder', lambda *_: self.refresh_list())

    # Emit and event that changes the active page of the Stack in the parent widget
    def on_activated_row(self, listbox, row: Gtk.ListBoxRow):
        self.filter_entry.set_search_mode(False)
        self.emit('selected-app', row._app)

    def trigger_search_mode(self):
        self.filter_entry.set_search_mode(
            not self.filter_entry.get_search_mode()
        )

    def refresh_list(self):
        self.installed_apps_list.remove_all()
        self.installed_apps_list_rows = []

        installed: List[AppImageListElement] = appimage_provider.list_installed()

        for i in installed:
            list_row = AppListBoxItem(i, activatable=True, selectable=False, hexpand=True)
            list_row.load_icon()
            self.installed_apps_list_rows.append(list_row)
            self.installed_apps_list.append(list_row)

        if installed:
            self.container_stack.set_visible_child(self.clamp_container)
        else:
            self.container_stack.set_visible_child(self.placeholder)

        self.installed_apps_list.append(self.no_apps_found_row)
        self.no_apps_found_row.set_visible(False)
        
        self.installed_apps_list.set_sort_func(lambda r1, r2: self.sort_installed_apps_list(r1, r2))
        self.installed_apps_list.invalidate_sort()

        # Keep the last check across navigation, but discard removed/replaced apps.
        self.apply_check_results(self.available, self.check_failures)

    def apply_check_results(self, available, failures):
        def current(results):
            filtered = {}
            for row in self.installed_apps_list_rows:
                app = row._app
                result = results.get(app.file_path)
                if not result:
                    continue
                if (app.version, app.size) == (result.el.version, result.el.size):
                    filtered[app.file_path] = result
            return filtered

        self.available = current(available)
        self.check_failures = current(failures)
        for row in self.installed_apps_list_rows:
            self.update_row(row)
        self.update_buttons()

    def update_row(self, row):
        path = row._app.file_path
        job = self.queue.active_job(path)
        failure = self.check_failures.get(path)
        row.set_tooltip_text(failure.message if failure and not job else None)
        row.update_available_btn.set_visible(not job and path in self.available)
        if job:
            row.update_version.set_label(job.label)
        else:
            row.set_update_version(row._app.version, row._app.size)
            if failure:
                row.update_version.set_label(f'{row.update_version.get_label()} · {failure.message}')

    def update_buttons(self):
        busy = self.queue.busy
        self.updates_btn.set_tooltip_text(None)
        self.updates_btn.set_sensitive(not busy and not self.checking)
        self.update_all_btn.set_visible(busy or bool(self.available))
        self.update_all_btn.set_label(_('View updates') if busy else self.UPDATE_ALL_LABEL)
        self.update_all_btn.set_sensitive(busy or not self.checking)
        if self.checking:
            self.updates_btn.set_label(self.CHECKING_FOR_UPDATES_LABEL)
        elif self.check_failures and not busy:
            label = next((error.message for error in self.check_failures.values() if error.rate_limited),
                         self.CHECK_FAILED_LABEL)
            self.updates_btn.set_label(label)
            self.updates_btn.set_tooltip_text(self.CHECK_FOR_UPDATES_LABEL)
        elif self.available or busy:
            self.updates_btn.set_icon_name('gl-arrow-circular-top-right')
            self.updates_btn.set_tooltip_text(self.CHECK_FOR_UPDATES_LABEL)
        else:
            self.updates_btn.set_label(self.CHECK_FOR_UPDATES_LABEL)

    def invalidate(self, path):
        if self.checking:
            self.invalidated.add(path)
        self.available.pop(path, None)
        self.check_failures.pop(path, None)

    def on_details_checked(self, details, manager, result, error):
        # A newer result in the details view supersedes the last bulk check.
        app = manager.el
        self.invalidate(app.file_path)
        if isinstance(error, GithubRateLimitError):
            self.check_failures[app.file_path] = _CheckFailure(app, str(error), rate_limited=True)
        elif error:
            self.check_failures[app.file_path] = _CheckFailure(app, _('Update check failed'))
        elif result is None:
            self.check_failures[app.file_path] = _CheckFailure(app, _('Release file not found'))
        elif result:
            self.available[app.file_path] = manager

    def on_job_changed(self, queue, job):
        path = job.app.file_path
        if job.result:
            self.invalidate(path)
        for row in self.installed_apps_list_rows:
            if row._app.file_path == path:
                if job.result:
                    row._app = job.result
                self.update_row(row)
        self.update_buttons()

    def on_fetch_updates_btn_clicked(self, *args):
        if self.checking or self.queue.busy:
            return

        self.checking = True
        self.invalidated.clear()
        self.update_buttons()
        self.fetch_updates(sorted((row._app for row in self.installed_apps_list_rows),
                                  key=lambda app: app.name.lower()))

    @_async
    def fetch_updates(self, apps):
        available = {}
        failures = {}
        for app in apps:
            try:
                manager = UpdateManagerChecker.check_url_for_app(app)
                if not manager:
                    continue
                result = manager.is_update_available()
                if result is None:
                    failures[app.file_path] = _CheckFailure(app, _('Release file not found'))
                elif result:
                    available[app.file_path] = manager
            except GithubRateLimitError as error:
                failures[app.file_path] = _CheckFailure(app, str(error), rate_limited=True)
            except Exception:
                logging.exception('Could not check for updates to %s', app.name)
                failures[app.file_path] = _CheckFailure(app, _('Update check failed'))

        self.complete_updates_fetch(available, failures)

    @idle
    def complete_updates_fetch(self, available, failures):
        self.checking = False
        for path in self.invalidated:
            for new, current in ((available, self.available), (failures, self.check_failures)):
                new.pop(path, None)
                if path in current:
                    new[path] = current[path]
        self.invalidated.clear()
        self.apply_check_results(available, failures)
        if not self.queue.busy and not self.available and not self.check_failures:
            self.updates_btn.set_label(self.NO_UPDATES_FOUND_LABEL)

    def trigger_filter_list(self, widget):
        if not self.installed_apps_list:
            return

        self.filter_query = widget.get_text()
        # self.installed_apps_list.invalidate_filter()

        for row in self.installed_apps_list_rows:
            if not getattr(row, 'force_show', False) and row._app.installed_status != InstalledStatus.INSTALLED:
                row.set_visible(False)
                continue

            if not len(self.filter_query):
                row.set_visible(True)
                continue

            visible = self.filter_query.lower().replace(' ', '') in row._app.name.lower()
            row.set_visible(visible)
            continue

        self.no_apps_found_row.set_visible(True)
        for row in self.installed_apps_list_rows:
            if row.get_visible():
                self.no_apps_found_row.set_visible(False)
                break

    def sort_installed_apps_list(self, row: AppListBoxItem, row1: AppListBoxItem):
        if (not hasattr(row1, '_app')):
            return 1

        if (not hasattr(row, '_app')) or (row._app.name.lower() < row1._app.name.lower()):
            return -1

        return 1

    def open_preferences(self, widget):
        pref = Preferences()
        pref.present()

    def on_update_all_btn_clicked(self, *args):
        if self.queue.busy or (self.available and not self.checking):
            self.emit('update-all', list(self.available.values()))

    def on_open_welcome_screen(self, widget):
        tutorial = WelcomeScreen()
        tutorial.present(self)
