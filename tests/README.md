Grab the test files here:

https://github.com/mijorus/gearlever-test-files

## Isolated update and URL tests

Run `tests/run-ui-tests.sh` from the checkout. The runner needs Flatpak,
the installed Gear Lever Flatpak (GNOME 50), and `mksquashfs`. It runs the
checkout in a private home with a GTK Broadway display, an isolated network
and a local HTTP server. The tests use temporary AppImages and mock host
commands and notifications. They do not update your installed applications.

Avoid unrestricted test discovery on a desktop. The legacy `test_cli.py`
suite calls `--remove-all` on the installed Gear Lever.
