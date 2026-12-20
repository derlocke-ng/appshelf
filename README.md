# AppShelf

AppShelf is a local fork of [Gear Lever 4.6.2](https://github.com/mijorus/gearlever/tree/4.6.2) for managing AppImages on Linux. It uses Python, GTK 4 and libadwaita.

## Install the local preview

The x86-64 bundle uses the GNOME 50 runtime. From the directory containing the bundle, run

```sh
flatpak install --user --bundle appshelf-0.1.1-x86_64.flatpak
flatpak run io.github.derlocke_ng.AppShelf
```

This preview has its own Flatpak ID, preferences and update settings. It does not import Gear Lever’s custom update sources. Both apps can still manage the same AppImages and desktop launchers. Let one finish updating an app before using the other to change it.

The Flatpak requests the same host filesystem access as Gear Lever to manage AppImages, icons and desktop entries. It uses the Flatpak service to launch apps and refresh the desktop database.

## Download an AppImage

Choose **Open from URL**, paste a direct HTTP or HTTPS link and select **Download**. A release page or HTML document will fail validation. Use a trusted source and prefer HTTPS. The file format check cannot establish who published the app.

Review the file and its hashes. Choose **Unlock** to read the app metadata, then **Move to the app menu** to integrate it. Going back discards a pending download. The download link is not saved as an update source. Embedded update information and manually configured sources work as before.

[Open from URL](docs/appshelf-url.png)

## Update apps

Use **Check for updates** and **Update all**, or open one app and choose **Update**. The app list stays usable during downloads. Choose **View updates** to check progress or cancel pending work. If an app is running, close it and retry the skipped update.

AppShelf reuses GitHub release information for ten minutes while open. If GitHub limits requests, AppShelf shows when you can try again. Other update sources still work.

Closing the window lets the current queue finish in the background. Reopening AppShelf shows the same session. Once the queue finishes with the window hidden, AppShelf sends a desktop notification and exits. Background checks at login remain optional and only report available updates.

[Update queue](docs/appshelf-updates.png) · [Browsing during an update](docs/appshelf-background.png)

## Build from source

With the GNOME 50 SDK and runtime installed, use the Flatpak manifest

```sh
flatpak-builder --user --force-clean build/ io.github.derlocke_ng.AppShelf.json
flatpak-builder --run build/ io.github.derlocke_ng.AppShelf.json appshelf
```

Run `tests/run-ui-tests.sh` for the isolated updater and URL tests. See [test setup](tests/README.md) for dependencies and isolation details.

## Credits and license

Based on Gear Lever by Lorenzo Paderi and its contributors. The original source and changes are available under the [GNU General Public License](COPYING), version 3 or later.
