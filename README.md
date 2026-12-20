<p align="center">
  <img src="data/icons/hicolor/scalable/apps/io.github.derlocke_ng.AppShelf.svg" width="104" alt="">
</p>

<h1 align="center">AppShelf</h1>
<p align="center">Organize, download and update AppImages on Linux.</p>

<p align="center">
  <a href="https://derlocke-ng.github.io/kiwi-repo/"><img src="https://img.shields.io/badge/Kiwi%20Repo-Install%20AppShelf-39732D?style=flat-square&amp;logo=flatpak&amp;logoColor=white" alt="Install AppShelf from Kiwi Repo"></a>
  <a href="https://github.com/derlocke-ng/appshelf/actions/workflows/release.yml"><img src="https://img.shields.io/github/actions/workflow/status/derlocke-ng/appshelf/release.yml?branch=main&amp;style=flat-square&amp;logo=githubactions&amp;logoColor=white&amp;label=build" alt="Flatpak build and tests on main"></a>
  <a href="COPYING"><img src="https://img.shields.io/badge/license-GPL--3.0--or--later-blue?style=flat-square" alt="GPL-3.0-or-later license"></a>
  <a href="https://github.com/derlocke-ng/appshelf/releases/latest"><img src="https://img.shields.io/github/v/release/derlocke-ng/appshelf?style=flat-square&amp;label=version&amp;color=2ea44f" alt="Latest stable version"></a>
  <a href="https://paypal.me/derlockeNG"><img src="https://img.shields.io/badge/PayPal-support%20the%20work-0070ba?style=flat-square&amp;logo=paypal&amp;logoColor=white" alt="Support derlocke-ng on PayPal"></a>
</p>

AppShelf is an independent fork of [Gear Lever](https://github.com/mijorus/gearlever) by **Lorenzo Paderi** and the [Gear Lever contributors](https://github.com/mijorus/gearlever/graphs/contributors). It adds direct downloads, a shared update queue and background progress.

<p align="center">
  <a href="docs/appshelf-background.png"><img src="docs/appshelf-background.png" width="32%" alt="Installed apps with downloads in progress"></a>
  <a href="docs/appshelf-url.png"><img src="docs/appshelf-url.png" width="32%" alt="Open from URL dialog"></a>
  <a href="docs/appshelf-updates.png"><img src="docs/appshelf-updates.png" width="32%" alt="Update queue showing completed and pending apps"></a>
</p>

## Get AppShelf

**[Kiwi Repo](https://derlocke-ng.github.io/kiwi-repo/) is the recommended way to install AppShelf on x86-64 Linux.** It provides signed stable releases through Flatpak. Enable automatic Flatpak updates on your desktop to keep AppShelf up to date. You still choose when to update your AppImages inside AppShelf.

In your software center, open the [Kiwi Repo file](https://derlocke-ng.github.io/kiwi-repo/kiwi.flatpakrepo) and then the [AppShelf installer](https://derlocke-ng.github.io/kiwi-repo/appshelf.flatpakref). Already using a GitHub bundle? [Switch to Kiwi Repo](#switch-from-a-github-bundle).

### Install from the terminal

On Bluefin, Fedora Silverblue and other Flatpak desktops, these commands install AppShelf for all accounts. Each person runs it with their own permissions and settings.

```sh
flatpak remote-add --system --if-not-exists kiwi https://derlocke-ng.github.io/kiwi-repo/kiwi.flatpakrepo
flatpak install --system kiwi io.github.derlocke_ng.AppShelf
```

For your account only, replace `--system` with `--user` in both commands. Use the same option when updating or switching sources.

- If Flatpak cannot find the GNOME 50 runtime, run `flatpak install flathub org.gnome.Platform//50` and retry. This runtime also works on GNOME 51 desktops.
- To update manually, run `flatpak update --system io.github.derlocke_ng.AppShelf`. For per-user installs on desktops without automatic updates, Kiwi Repo also provides an [optional hourly timer](https://github.com/derlocke-ng/kiwi-repo#updates).

### Switch from a GitHub bundle

Let any downloads finish and close AppShelf. Check whether your current installation is `user` or `system` so you can switch sources without installing a second copy.

```sh
flatpak list --app --columns=application,version,origin,installation | grep -F io.github.derlocke_ng.AppShelf
```

Once [Kiwi Repo](https://derlocke-ng.github.io/kiwi-repo/) offers your version or newer, run the following commands. For a `user` installation, replace `--system` with `--user` throughout.

```sh
flatpak remote-add --system --if-not-exists kiwi https://derlocke-ng.github.io/kiwi-repo/kiwi.flatpakrepo
flatpak install --system --reinstall kiwi io.github.derlocke_ng.AppShelf
flatpak info --system --show-origin io.github.derlocke_ng.AppShelf
```

The last command should print `kiwi`. Your preferences and AppImage update sources stay in place.

<details>
<summary>Alternative download from GitHub (manual updates)</summary>

Download the **x86-64 Flatpak** and its matching `.sha256` file from the [latest GitHub release](https://github.com/derlocke-ng/appshelf/releases/latest). For version 1.0.1, run these commands in your download folder.

```sh
sha256sum --check appshelf-1.0.1-x86_64.flatpak.sha256 &&
flatpak install --system --or-update --bundle ./appshelf-1.0.1-x86_64.flatpak
```

Repeat with the new files for each release. A standalone bundle does not configure automatic updates.

</details>

We also plan to publish AppShelf on [Flathub](https://flathub.org/).

## Add an AppImage

Drag a file onto AppShelf, choose **Open**, or use **Open from URL** with a direct link to an AppImage. A release page won't work. Prefer HTTPS and download only from publishers you trust.

Review the file and its hashes. Choose **Unlock** to read the app metadata, then **Move to the app menu** to integrate it. Going back discards a pending download. The file format check alone cannot verify the publisher.

AppShelf reads embedded update information when available. You can also configure an update source in the app’s details. A one-time download link is kept separate from that setting.

## Update your apps

- Choose **Check for updates** and **Update all**, or open a single app and choose **Update**. If an app is running, close it and retry the skipped update.
- Go back to your library while downloads continue. **View updates** reopens the same queue.
- Close the window to let active updates finish in the background. Reopen AppShelf to see progress, or leave it closed to receive a notification when the queue finishes.

AppShelf reuses GitHub release information for ten minutes while open. If GitHub limits requests, AppShelf shows when you can try again. Other update sources still work.

For a GitHub update source, paste the repository or release download URL into **Owner/repository or GitHub URL**. If the filename changes with each version, replace just the version with `*`, as in `Tool-*-x86_64.AppImage`. Leave **Release tag** blank for the latest release, or enter a tag such as `twilight` to follow that channel. If several editions match, narrow the filename pattern.

## Build from source

AppShelf uses Python, GTK 4 and libadwaita. Install Git, Flatpak and Flatpak Builder, then install the GNOME 50 runtime and SDK. The commands below assume Flathub is configured.

```sh
git clone https://github.com/derlocke-ng/appshelf.git
cd appshelf
flatpak install flathub org.gnome.Platform//50 org.gnome.Sdk//50
flatpak-builder --user --jobs=2 --install --force-clean build/ io.github.derlocke_ng.AppShelf.json
flatpak run io.github.derlocke_ng.AppShelf
```

AppShelf has its own Flatpak ID, preferences and update sources. You can keep Gear Lever installed. Both apps can change the same AppImages and launchers, so let one finish before using the other to update the same file.

**Permissions.** AppShelf uses the network for downloads and update checks. It requests read and write access to host files so it can manage AppImages outside your home folder. It can run host commands through the Flatpak service to launch apps, detect running processes and refresh desktop entries.

Starting with 0.1.2, AppShelf stores temporary downloads in its own cache so you can preview an AppImage before installing it. It extracts metadata in Flatpak’s private temporary directory and no longer requests access to the host’s shared `/tmp` directory.

The Flatpak build compiles 7-Zip, DwarFS and the SquashFS extractor from pinned sources. The first build also downloads and compiles the Boost libraries used by DwarFS. Two parallel jobs keep memory usage down on smaller machines.

For native packages, Meson installs the `get_appimage_offset` helper alongside `appshelf`. The external tools for inspecting and extracting images include `7zz`, `dwarfsck`, `dwarfsextract`, `unsquashfs`, `readelf`, `strings` and `file`.

## Testing

The [build workflow](https://github.com/derlocke-ng/appshelf/actions/workflows/release.yml) builds and tests an x86-64 Flatpak on pushes to `main` and pull requests. Choose a successful run on `main` and download the AppShelf artifact for a test build. The archive includes the Flatpak and a SHA-256 checksum.

Run [the isolated test suite](tests/README.md) with `tests/run-ui-tests.sh`. It uses temporary AppImages, a private display and a local HTTP server.

## Releases and dependency checks

The last module in the [Flatpak manifest](io.github.derlocke_ng.AppShelf.json) pins AppShelf to a stable commit. That commit’s [meson.build](meson.build) sets the app version. The manifest’s `runtime-version` selects the GNOME libraries.

For development builds and releases, GitHub Actions uses the checked-out source in a temporary copy of the manifest and verifies the packaged code and version. Update the stable pin separately when you want local manifest builds to use a newer release.

To publish, open [Build and release AppShelf](https://github.com/derlocke-ng/appshelf/actions/workflows/release.yml), choose **Run workflow** on `main`, then select an operation.

| Operation | Result |
| --- | --- |
| `build` | Test the current version and upload an artifact. This is the default. |
| `build-gnome-51` | Build and test the same source with the GNOME 51 runtime and SDK. This manual check leaves the stable manifest and releases unchanged. |
| `preview-patch` | Build and test the next patch version without updating the repository or publishing. |
| `release-patch` | Publish a fix, for example 0.1.1 → 0.1.2. |
| `release-minor` | Publish new features, for example 0.1.1 → 0.2.0. |
| `release-major` | Publish a major change, for example 0.1.1 → 1.0.0. |

Add release notes or leave the field blank to use recent commit subjects. The workflow updates Meson, AppStream and the installation instructions. After the build and tests pass, it commits the version, tags that commit and publishes the Flatpak and checksum. If `main` changes during the build, start a new run. Pushing a matching version tag manually also remains supported.

[Check AppShelf dependencies](https://github.com/derlocke-ng/appshelf/actions/workflows/dependencies.yml) maintains one issue assigned to the repository owner. It comments only when new entries appear. Run it manually to see exact versions without posting. Dependency versions and checksums stay pinned until a maintainer updates them.

- **Monthly** on the first of the month, the workflow reports new major versions of Python packages, native dependencies and GitHub Actions. It prefers explicit LTS releases when available and otherwise uses stable releases. It skips date-based versions of 7-Zip and certifi.
- **Daily** the workflow checks newer stable releases of native dependencies and commit-pinned Actions for published security fixes, including minor and patch releases. It considers the latest 100 GitHub releases per project and also reads the 7-Zip and Boost release notes. The issue links to public announcements for review. This can miss unlabelled fixes or include changes unrelated to AppShelf.
- **Python security alerts** come separately through [GitHub Dependabot](https://github.com/derlocke-ng/appshelf/security/dependabot). The build tests check that `requirements.txt` matches the Python packages bundled in the Flatpak. Choose delivery options in [GitHub notification settings](https://github.com/settings/notifications).

## Support AppShelf

[Support derlocke-ng on PayPal](https://paypal.me/derlockeNG)

## Credits and license

AppShelf builds on [Gear Lever 4.6.2](https://github.com/mijorus/gearlever/tree/4.6.2). Thank you to [Lorenzo Paderi (mijorus)](https://github.com/mijorus), the developers, translators, designers and testers who made Gear Lever possible. The original Git history, copyright notices and translator credits are preserved.

[derlocke-ng](https://github.com/derlocke-ng) created and maintains AppShelf. Their experience managing AppImages shaped two of the fork’s main features, direct downloads from URLs and an update queue that keeps working while you browse other apps.

The [GNU General Public License, version 3 or later](COPYING) applies to AppShelf and its changes to Gear Lever.

> [!NOTE]
> **AI disclosure**
>
> derlocke-ng used OpenAI Codex extensively to implement URL import and update handling, write automated tests, and prepare the branding, Flatpak packaging, release workflows, metadata and documentation. The screenshots show the running application with sample data.
>
> Mistakes can still happen. Please [report issues](https://github.com/derlocke-ng/appshelf/issues)
> with the AppShelf version, Linux distribution and steps to reproduce. Remove personal paths and private download links from logs before sharing them.
