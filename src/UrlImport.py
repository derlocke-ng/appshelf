import logging
from typing import Callable
from urllib.parse import urlsplit

from gi.repository import Adw, GLib, Gtk

from .lib.async_utils import _async, idle
from .lib.utils import has_appimage_header
from .models.StaticFileUpdater import StaticFileUpdater


def parse_download_url(text: str) -> str | None:
    url = text.strip()
    try:
        parts = urlsplit(url)
        if (parts.scheme in ('http', 'https') and parts.hostname and
                parts.username is None and parts.port != 0 and
                not any(c.isspace() or c == '\\' for c in url)):
            return parts._replace(fragment='').geturl()
    except ValueError:
        # urlsplit and .port reject malformed IPv6 addresses and ports.
        pass
    return None


class UrlImport:
    """Download a temporary file for the normal AppImage review and integration flow."""

    def __init__(self, parent: Adw.Window, on_downloaded: Callable[[str], bool]):
        self.parent = parent
        self.on_downloaded = on_downloaded
        self.dialog = None
        self.active = None
        self.preview = None

    def present(self):
        if self.dialog:
            return

        self.dialog = Adw.Dialog(title=_('Open from URL'), content_width=460,
                                 follows_content_size=True, can_close=False)
        self.dialog.connect('close-attempt', self.cancel)
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar(show_start_title_buttons=False, show_end_title_buttons=False)
        cancel = Gtk.Button(label=_('Cancel'))
        cancel.connect('clicked', self.cancel)
        header.pack_start(cancel)
        self.download_button = Gtk.Button(label=_('Download'), sensitive=False)
        self.download_button.add_css_class('suggested-action')
        self.download_button.connect('clicked', self._start)
        header.pack_end(self.download_button)
        toolbar.add_top_bar(header)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                       margin_start=24, margin_end=24, margin_top=12, margin_bottom=24)
        group = Adw.PreferencesGroup(description=_(
            'Paste a direct AppImage link from a source you trust. '
            'You can review the app before integrating it.'
        ))
        self.entry = Adw.EntryRow(title=_('AppImage URL'), input_purpose=Gtk.InputPurpose.URL)
        self.entry.connect('changed', self._on_changed)
        self.entry.connect('entry-activated', self._start)
        group.add(self.entry)
        body.append(group)
        self.error = Gtk.Label(wrap=True, xalign=0, visible=False)
        self.error.add_css_class('error')
        body.append(self.error)
        self.progress = Gtk.ProgressBar(visible=False, show_text=True)
        body.append(self.progress)
        toolbar.set_content(body)
        self.dialog.set_child(toolbar)
        self.dialog.set_default_widget(self.download_button)
        self.dialog.present(self.parent)
        self.entry.grab_focus()

    def _on_changed(self, entry):
        self.error.set_visible(False)
        self.download_button.set_sensitive(bool(entry.get_text().strip()))

    def _start(self, widget):
        if self.active:
            return
        url = parse_download_url(self.entry.get_text())
        if not url:
            self.error.set_label(_('Enter a valid HTTP or HTTPS link.'))
            self.error.set_visible(True)
            return

        self.active = StaticFileUpdater(el=None, embedded=url)
        self.error.set_visible(False)
        self.entry.set_sensitive(False)
        self.download_button.set_sensitive(False)
        self.progress.set_fraction(0)
        self.progress.set_text(_('Downloading…'))
        self.progress.set_visible(True)
        GLib.timeout_add(100, self._pulse, self.active)
        self._download(self.active)

    def _pulse(self, manager):
        if manager is not self.active or self.progress.get_fraction() > 0:
            return False
        self.progress.pulse()
        return True

    @idle
    def _progress(self, manager, fraction):
        if manager is self.active and fraction > 0:
            self.progress.set_text(None)
            self.progress.set_fraction(fraction)

    @_async
    def _download(self, manager):
        try:
            path, _etag = manager.download(lambda fraction: self._progress(manager, fraction))
            if not has_appimage_header(path):
                path = None
            self._finished(manager, path)
        except Exception as error:
            # A request error can include the full URL, including signed parameters.
            logging.debug('AppImage download failed (%s)', type(error).__name__)
            self._finished(manager, None, _('Download failed. Check the link and try again.'))

    @idle
    def _finished(self, manager, path, error=None):
        # A cancelled request may finish after another import has started.
        if manager is not self.active:
            manager.cleanup()
            return
        self.active = None
        try:
            if path and self.on_downloaded(path):
                self.preview = manager
                self.cancel()
                return
        except Exception:
            logging.exception('Could not open the downloaded AppImage')

        manager.cleanup()
        self.progress.set_visible(False)
        self.error.set_label(error or _('This link did not return a valid AppImage.'))
        self.error.set_visible(True)
        self.entry.set_sensitive(True)
        self.download_button.set_sensitive(True)
        self.entry.grab_focus()

    def cancel(self, *args):
        if self.active:
            self.active.cancel_download()
            self.active = None
        if self.dialog:
            self.dialog.force_close()
            self.dialog = None

    def cleanup(self):
        if self.preview:
            self.preview.cleanup()
            self.preview = None
