from gi.repository import Gtk, Adw

from .UpdateQueue import State, UpdateQueue
from .components.AppListBoxItem import AppListBoxItem


class MultiUpdate(Gtk.ScrolledWindow):
    """Show the current batch, including skipped, failed or cancelled updates."""

    def __init__(self, queue: UpdateQueue):
        super().__init__()
        self.queue = queue
        self.rows = {}
        self.app_list_box = Gtk.ListBox(css_classes=['boxed-list'])
        self.cancel_update_btn = Gtk.Button(label=_('Cancel update'), valign=Gtk.Align.CENTER)
        self.cancel_update_btn.connect('clicked', self.on_cancel_update_btn)

        header = Gtk.Box(spacing=10)
        header.append(Gtk.Label(label=_('App updates'), css_classes=['title-2'],
                                hexpand=True, xalign=0))
        header.append(self.cancel_update_btn)

        self.progress_bar = Gtk.ProgressBar()
        self.status = Gtk.Label(xalign=0, wrap=True, css_classes=['dim-label'])
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        main_box.append(header)
        main_box.append(self.progress_bar)
        main_box.append(self.status)
        main_box.append(self.app_list_box)
        self.set_child(Adw.Clamp(child=main_box, maximum_size=600, margin_top=20,
                                 margin_bottom=20))
        queue.connect('changed', self.on_job_changed)

    def on_job_changed(self, queue, job):
        path = job.app.file_path
        jobs = queue.jobs.values()
        if job.state == State.QUEUED:
            if job is next(iter(jobs)):
                self.app_list_box.remove_all()
                self.rows.clear()
            elif path in self.rows:
                self.app_list_box.remove(self.rows.pop(path))

            row = AppListBoxItem(job.app, activatable=False, selectable=False)
            row.load_icon()
            row.update_version.set_wrap(True)
            self.rows[path] = row
            self.app_list_box.append(row)

        row = self.rows[path]
        row.update_version.set_label(f'{job.label} — {job.error}' if job.error else job.label)
        self.progress_bar.set_fraction(
            sum(j.progress if j.active else 1 for j in jobs) / len(jobs)
        )
        self.progress_bar.set_visible(queue.busy)
        if queue.busy:
            self.status.set_label(_('Updates will continue if you close this window.'))
        else:
            self.status.set_label(queue.summary)
        self.cancel_update_btn.set_visible(queue.busy)
        self.cancel_update_btn.set_sensitive(any(j.cancellable for j in jobs))

    def on_cancel_update_btn(self, button):
        for job in self.queue.jobs.values():
            self.queue.cancel(job)
