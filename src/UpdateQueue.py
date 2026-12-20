import logging
from dataclasses import dataclass
from enum import Enum, auto

from gi.repository import GLib, GObject

from .lib.async_utils import _async
from .models.Models import DownloadInterruptedException
from .models.UpdateManager import UpdateManager
from .providers.AppImageProvider import AppImageListElement
from .providers.providers_list import appimage_provider


class State(Enum):
    QUEUED = auto()
    DOWNLOADING = auto()
    CANCELLING = auto()
    INSTALLING = auto()
    UPDATED = auto()
    SKIPPED = auto()
    CANCELLED = auto()
    FAILED = auto()


@dataclass
class UpdateJob:
    manager: UpdateManager
    state: State = State.QUEUED
    progress: float = 0
    result: AppImageListElement | None = None
    error: str = ''

    @property
    def app(self):
        return self.manager.el

    @property
    def active(self):
        return self.state in (State.QUEUED, State.DOWNLOADING, State.CANCELLING, State.INSTALLING)

    @property
    def cancellable(self):
        return self.state in (State.QUEUED, State.DOWNLOADING)

    @property
    def label(self):
        return {
            State.QUEUED: _('Queued'),
            State.DOWNLOADING: _('Downloading…') if not self.progress else f'{self.progress:.0%}',
            State.CANCELLING: _('Cancelling…'),
            State.INSTALLING: _('Installing…'),
            State.UPDATED: _('Updated'),
            State.SKIPPED: _('Close the running app and try again'),
            State.CANCELLED: _('Cancelled'),
            State.FAILED: _('Update failed'),
        }[self.state]


class UpdateQueue(GObject.Object):
    """Serialise single and bulk updates independently of the visible page.

    Job transitions and signals run on the main loop. In particular, cancellation
    and the decision to install a completed download cannot race each other.
    """
    __gsignals__ = {
        'changed': (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        'finished': (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self):
        super().__init__()
        self.jobs: dict[str, UpdateJob] = {}

    @property
    def busy(self):
        return any(job.active for job in self.jobs.values())

    @property
    def summary(self):
        if len(self.jobs) == 1:
            job = next(iter(self.jobs.values()))
            return _('{app} — {status}').format(app=job.app.name, status=job.label)
        return _('Updated {count} of {total} apps').format(
            count=sum(job.state == State.UPDATED for job in self.jobs.values()),
            total=len(self.jobs))

    def active_job(self, path):
        job = self.jobs.get(path)
        return job if job and job.active else None

    def enqueue(self, managers):
        start = not self.busy
        if start:
            self.jobs.clear()

        added = []
        for manager in managers:
            path = manager.el.file_path
            previous = self.jobs.get(path)
            if previous and (previous.active or previous.state == State.UPDATED):
                continue

            # Put retries at the end of the pending work.
            self.jobs.pop(path, None)
            job = UpdateJob(manager)
            self.jobs[path] = job
            added.append(job)

        for job in added:
            self.emit('changed', job)
        if start and added:
            self._advance()

    def cancel(self, job):
        if job.state == State.QUEUED:
            job.state = State.CANCELLED
        elif job.state == State.DOWNLOADING:
            job.state = State.CANCELLING
            job.manager.cancel_download()
        else:
            return

        self.emit('changed', job)

    def _advance(self):
        for job in self.jobs.values():
            if job.state == State.QUEUED:
                job.state = State.DOWNLOADING
                self.emit('changed', job)
                self._download(job)
                return

        self.emit('finished')

    @_async
    def _download(self, job):
        try:
            if appimage_provider.is_app_running(job.app):
                GLib.idle_add(self._finish, job, State.SKIPPED)
                return

            path, _etag = job.manager.download(
                lambda fraction: GLib.idle_add(self._progress, job, fraction)
            )
            GLib.idle_add(self._downloaded, job, path)
        except DownloadInterruptedException:
            GLib.idle_add(self._finish, job, State.CANCELLED)
        except Exception as error:
            logging.exception('Update download failed for %s', job.app.name)
            GLib.idle_add(self._finish, job, State.FAILED, error)

    def _progress(self, job, fraction):
        if job.state == State.DOWNLOADING:
            job.progress = min(1, max(job.progress, fraction))
            self.emit('changed', job)

    def _downloaded(self, job, path):
        if job.state == State.CANCELLING:
            self._finish(job, State.CANCELLED)
            return

        job.state = State.INSTALLING
        job.progress = 1
        self.emit('changed', job)
        self._install(job, path)

    @_async
    def _install(self, job, path):
        try:
            result = appimage_provider.install_update(job.app, path)
            GLib.idle_add(self._finish, job, State.UPDATED, None, result)
        except Exception as error:
            logging.exception('Update installation failed for %s', job.app.name)
            GLib.idle_add(self._finish, job, State.FAILED, error)

    def _finish(self, job, state, error=None, result=None):
        try:
            job.manager.cleanup()
        except Exception:
            logging.exception('Could not remove temporary download for %s', job.app.name)

        job.state = State.CANCELLED if job.state == State.CANCELLING else state
        job.result = result
        if error and job.state == State.FAILED:
            job.error = getattr(error, 'message', str(error))
        self.emit('changed', job)
        self._advance()
