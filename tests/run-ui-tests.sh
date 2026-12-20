#!/bin/sh
# The installed Flatpak supplies the runtime and dependencies only.
# Test the Python/UI files in this checkout.
set -eu
cd "$(dirname "$0")/.."
runtime=io.github.derlocke_ng.AppShelf
if ! flatpak info "$runtime" >/dev/null 2>&1; then
    runtime=it.mijorus.gearlever
fi
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT

mkdir "$stage/AppDir" "$stage/releases" "$stage/tests"
cp -R src data/*.gschema.xml "$stage"
# The legacy test_cli.py runs --remove-all against the installed application.
# Only stage the isolated suites.
cp tests/test_ui_updates.py tests/test_download.py tests/test_url_import.py tests/test_first_run.py \
    tests/test_update_queue.py tests/test_update_commands.py tests/test_release_assets.py \
    tests/test_multi_install.py "$stage/tests"
cp src/assets/App-image-logo.png "$stage/AppDir/fixture.png"

# Inert type 2 fixtures with real SquashFS metadata. Different lengths let
# the static URL manager detect the update from a normal HTTP HEAD request.
demo=src/assets/demo.AppImage
head -c "$(sh build-aux/get_appimage_offset.sh "$demo")" "$demo" > "$stage/runtime"
for app in Alpha Beta; do
    for version in 1.0 2.0.0; do
        cat > "$stage/AppDir/fixture.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=$app
Exec=true
Icon=fixture
X-AppImage-Version=$version
EOF
        mksquashfs "$stage/AppDir" "$stage/root.squashfs" -noappend -quiet -no-progress \
            -no-fragments -noD -noI -nopad -no-xattrs
        cat "$stage/runtime" "$stage/root.squashfs" > "$stage/releases/$app-$version.AppImage"
    done
done

# Build the same metadata behind the ELF runtime using the host's DwarFS
# writer. Only the reader and extractor are needed inside the Flatpak.
if command -v mkdwarfs >/dev/null; then
    mkdwarfs --log-level=error --header="$stage/runtime" -i "$stage/AppDir" \
        -o "$stage/releases/DwarFS.AppImage"
fi

# No access to the user's apps, display, session bus or external network.
# Broadway gives GTK a private display without requiring an X server.
flatpak run --sandbox --die-with-parent --unshare=network --command=sh --filesystem="$stage:ro" \
    --cwd="$stage" "$runtime" -ec '
    HOME=$(mktemp -d)
    export HOME GEARLEVER_TEST_HOME="$HOME" GSETTINGS_SCHEMA_DIR="$HOME"
    export XDG_RUNTIME_DIR="$HOME" XDG_CONFIG_HOME="$HOME/.config" XDG_DATA_HOME="$HOME/.local/share"
    export XDG_STATE_HOME="$HOME/.local/state" XDG_CACHE_HOME="$HOME/.cache"
    export GSETTINGS_BACKEND=memory GDK_BACKEND=broadway BROADWAY_DISPLAY=:17 GTK_A11Y=none LC_ALL=C.UTF-8
    mkdir -p "$XDG_CONFIG_HOME"
    glib-compile-resources --sourcedir=src --target="$HOME/gearlever.gresource" src/gearlever.gresource.xml
    glib-compile-schemas --targetdir="$HOME" .
    stop_test_display() {
        kill "$display_pid" 2>/dev/null || true
        wait "$display_pid" 2>/dev/null || true
    }
    gtk4-broadwayd --unixsocket="$HOME/ui.socket" :17 &
    display_pid=$!
    trap stop_test_display EXIT
    trap "exit 129" HUP
    trap "exit 130" INT
    trap "exit 143" TERM
    dbus-run-session -- python3 -B -m unittest discover -s tests -v "$@"
' sh "$@"
