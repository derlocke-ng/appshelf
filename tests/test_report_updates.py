"""Offline tests for the two schedules sharing one GitHub issue."""
import json
import os
import subprocess
import unittest
from importlib import import_module
from unittest.mock import patch


reporter = import_module('build-aux.report_updates')
ISSUES = 'repos/example/appshelf/issues'
ISSUE = ISSUES + '/37'
MAJOR = '''| Dependency | Current | New major | Channel |
| --- | --- | --- | --- |
| [example](https://pypi.org/project/example/) | `1.x` | `2.x` | Stable |
'''
SECURITY = '''| Dependency | Security release |
| --- | --- |
| example/tool | [v1.2.3](https://github.com/example/tool/releases/tag/v1.2.3) |
'''


def existing(body, state='open'):
    return {'user': {'login': 'github-actions[bot]'}, 'number': 37, 'state': state, 'body': body}


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            'GITHUB_REPOSITORY': 'example/appshelf', 'GITHUB_REPOSITORY_OWNER': 'example',
        }, clear=True))
        self.lookup = self.enterContext(patch('subprocess.check_output'))
        self.write = self.enterContext(patch('subprocess.run'))
        self.issues = []

    def send(self, channel, text):
        # Return the managed issue on the second page, after lookalikes.
        others = [dict(existing(reporter.MARKER), user=None),
                  dict(existing(reporter.MARKER), user={'login': 'other'}),
                  dict(existing(reporter.MARKER), pull_request={})]
        self.lookup.return_value = json.dumps([others, self.issues])
        self.write.reset_mock()
        reporter.publish(channel, text)
        requests = []
        for call in self.write.call_args_list:
            command = call.args[0]
            method, path = command[4:6]
            fields = json.loads(call.kwargs['input'])
            requests.append((method, path))
            if path == ISSUES:
                self.assertEqual(fields['assignees'], ['example'])
                self.issues.append(existing(fields['body']))
            elif path == ISSUE:
                self.issues[0].update(fields)
        return requests

    def test_one_issue_preserves_each_section_and_notifies_only_on_additions(self):
        self.assertEqual(self.send('security', ''), [])
        self.assertEqual(self.send('major', MAJOR), [('POST', ISSUES)])
        self.assertEqual(self.send('major', MAJOR), [])
        self.assertEqual(self.send('security', SECURITY), [('PATCH', ISSUE), ('POST', ISSUE + '/comments')])
        issue, = self.issues
        self.assertIn(MAJOR.strip(), issue['body'])
        self.assertIn(SECURITY.strip(), issue['body'])
        self.assertEqual(self.send('security', SECURITY), [])
        self.assertEqual(self.send('major', ''), [('PATCH', ISSUE)])
        self.assertEqual(issue['state'], 'open')
        self.assertIn(SECURITY.strip(), issue['body'])
        self.assertEqual(self.send('security', ''), [('PATCH', ISSUE)])
        self.assertEqual(issue['state'], 'closed')
        self.assertEqual(self.send('security', ''), [])
        self.assertEqual(self.send('major', MAJOR), [('PATCH', ISSUE)])
        self.assertEqual(issue['state'], 'open')
        self.assertEqual(len(self.issues), 1)

    def test_no_noise_for_reordered_duplicate_or_removed_rows(self):
        extra = SECURITY.splitlines()[-1].replace('1.2.3', '1.2.4')
        self.assertEqual(self.send('security', SECURITY + extra), [('POST', ISSUES)])
        header, row = SECURITY.strip().rsplit('\n', 1)
        self.assertEqual(self.send('security', '\n'.join([header, extra, row, row])), [])
        self.assertEqual(self.send('security', SECURITY), [('PATCH', ISSUE)])
        self.assertEqual(self.send('major', MAJOR), [('PATCH', ISSUE), ('POST', ISSUE + '/comments')])
        self.assertEqual(self.send('security', ''), [('PATCH', ISSUE)])
        self.assertIn(MAJOR.strip(), self.issues[0]['body'])

    def test_migrate_old_monthly_issue(self):
        self.issues = [existing(reporter.MARKER + '\nNew major versions are available. More info.\n\n' + MAJOR)]
        self.assertEqual(self.send('security', SECURITY), [('PATCH', ISSUE), ('POST', ISSUE + '/comments')])
        self.assertIn(MAJOR.strip(), self.issues[0]['body'])
        self.issues = [existing(reporter.MARKER + '\nNo new major versions match the LTS preference.', 'closed')]
        self.assertEqual(self.send('security', SECURITY), [('PATCH', ISSUE)])

    def test_failed_or_ambiguous_lookup_makes_no_writes(self):
        self.lookup.side_effect = subprocess.CalledProcessError(1, 'gh')
        with self.assertRaises(subprocess.CalledProcessError):
            self.send('major', MAJOR)
        self.write.assert_not_called()
        self.lookup.side_effect = None
        for count in (1, 2):
            self.issues = [existing(reporter.MARKER + '\nMalformed')] * count
            with self.assertRaises(ValueError):
                self.send('security', SECURITY)
            self.write.assert_not_called()

    def test_incomplete_or_wrong_channel_cannot_clear_a_table(self):
        self.send('major', MAJOR)
        for text in ('\n', '\n'.join(MAJOR.splitlines()[:2]), SECURITY):
            with self.assertRaises(ValueError):
                self.send('major', text)
            self.write.assert_not_called()

    def test_failed_issue_update_never_posts_a_comment(self):
        self.send('major', MAJOR)
        self.write.side_effect = subprocess.CalledProcessError(1, 'gh')
        with self.assertRaises(subprocess.CalledProcessError):
            self.send('security', SECURITY)
        self.write.assert_called_once()
        self.assertIn('PATCH', self.write.call_args.args[0])
