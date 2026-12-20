#!/bin/sh
set -eu

# All header dependencies are local, including CMake's optional downloads.
export CPLUS_INCLUDE_PATH="$PWD/deps/utfcpp/source:$PWD/deps/json/include"
# Limit debug information for the memory-intensive C++ translation units.
export CXXFLAGS="${CXXFLAGS:-} -g1"
cmake -S . -B build -G Ninja \
    -DCMAKE_BUILD_TYPE=Release -DDWARFS_OPTIMIZE=2 \
    -DBUILD_SHARED_LIBS=OFF -DWITH_FUSE_DRIVER=OFF -DWITH_DESKTOP_INTEGRATION=OFF \
    -DWITH_MAN_OPTION=OFF -DWITH_MAN_PAGES=OFF -DUSE_JEMALLOC=OFF \
    -DFETCHCONTENT_FULLY_DISCONNECTED=ON \
    -DFETCHCONTENT_SOURCE_DIR_RANGE-V3="$PWD/deps/range-v3" \
    -DFETCHCONTENT_SOURCE_DIR_PARALLEL-HASHMAP="$PWD/deps/parallel-hashmap"
cmake --build build --parallel "$FLATPAK_BUILDER_N_JOBS" --target dwarfsck dwarfsextract

install -Dm755 build/dwarfsck build/dwarfsextract -t "$FLATPAK_DEST/bin"
licenses="$FLATPAK_DEST/share/licenses/$FLATPAK_ID/dwarfs"
install -Dm644 LICENSE LICENSES/*.txt -t "$licenses"
install -Dm644 deps/json/LICENSE.MIT "$licenses/nlohmann-json.txt"
install -Dm644 deps/range-v3/LICENSE.txt "$licenses/range-v3.txt"
install -Dm644 deps/parallel-hashmap/LICENSE "$licenses/parallel-hashmap.txt"
install -Dm644 deps/utfcpp/LICENSE "$licenses/utfcpp.txt"
