import gettext
import time
import unittest
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gi.repository import GLib

gettext.install('gearlever')

from src.UpdateQueue import State, UpdateQueue


def manager(name):
    result = Mock(el=SimpleNamespace(name=name, file_path=f'/{name}'))
    result.download.return_value = (f'/{name}.new', '')
    return result


class TestUpdateQueue(unittest.TestCase):
    def setUp(self):
        self.provider = self.enterContext(patch('src.UpdateQueue.appimage_provider'))
        self.provider.is_app_running.return_value = False
        self.queue = UpdateQueue()
        self.finished = Mock()
        self.queue.connect('finished', self.finished)

    def wait(self):
        deadline = time.monotonic() + 5
        while self.queue.busy:
            if time.monotonic() > deadline:
                self.fail('Queue stalled')
            if not GLib.MainContext.default().iteration(False):
                time.sleep(0.001)
        self.finished.assert_called_once_with(self.queue)

    def test_duplicates_and_late_additions(self):
        first, second = manager('A'), manager('B')
        self.queue.enqueue([first, first])
        self.queue.enqueue([manager('A'), second])
        self.wait()
        self.assertEqual(list(self.queue.jobs.keys()), ['/A', '/B'])
        self.assertEqual(self.provider.install_update.call_count, 2)
        for source in (first, second):
            source.download.assert_called_once()
            source.cleanup.assert_called_once()

    def test_cancel_between_download_and_install(self):
        first, second = manager('A'), manager('B')
        self.queue.enqueue([first, second])
        # Even if the worker has finished, it has not returned to the GTK loop.
        for job in self.queue.jobs.values():
            self.queue.cancel(job)
        self.wait()
        self.assertEqual([j.state for j in self.queue.jobs.values()],
                         [State.CANCELLED, State.CANCELLED])
        first.cancel_download.assert_called_once()
        first.cleanup.assert_called_once()
        second.download.assert_not_called()
        self.provider.install_update.assert_not_called()

    def test_running_app_and_install_failure_do_not_stop_batch(self):
        sources = [manager(name) for name in 'ABC']
        self.provider.is_app_running.side_effect = [True, False, False]
        self.provider.install_update.side_effect = [OSError('disk full'), sources[2].el]
        with self.assertLogs(level='ERROR'):
            self.queue.enqueue(sources)
            self.wait()

        self.assertEqual([j.state for j in self.queue.jobs.values()],
                         [State.SKIPPED, State.FAILED, State.UPDATED])
        self.assertEqual(self.queue.jobs['/B'].error, 'disk full')
        sources[0].download.assert_not_called()
        for source in sources:
            source.cleanup.assert_called_once()

    def test_progress_runs_on_main_thread_and_never_goes_backwards(self):
        threads = []
        progress = []

        def observe(queue, job):
            threads.append(get_ident())
            progress.append(job.progress)

        def download(report):
            for value in (0, 0.6, 0.5, 1.01):
                report(value)
            return '/A.new', ''

        source = manager('A')
        source.download.side_effect = download
        self.queue.connect('changed', observe)
        self.queue.enqueue([source])
        self.wait()
        self.assertEqual(set(threads), {get_ident()})
        self.assertIn(0.6, progress)
        self.assertEqual(progress, sorted(progress))
        self.assertEqual(progress[-1], 1)
