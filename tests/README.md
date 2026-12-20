## Isolated update and URL tests

Run `tests/run-ui-tests.sh` from the checkout. The runner needs Flatpak,
the AppShelf Flatpak (or Gear Lever 4.6.2) and `mksquashfs`. It runs the
checkout in a private home with a GTK Broadway display, an isolated network
and a local HTTP server. The tests use temporary AppImages and mock host
commands and notifications. They do not update your installed applications.

## Legacy CLI tests

The separate `test_cli.py` suite is disabled by default. It runs
`--remove-all` against the installed app. Only use it with a disposable
installation and the [upstream test files](https://github.com/mijorus/gearlever-test-files).
