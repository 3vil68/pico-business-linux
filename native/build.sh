#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Build in this checkout as a regular user. No SteamVR registration or system install.
set -euo pipefail
cd -- "$(dirname -- "$0")"

usage() {
    echo 'Usage: bash native/build.sh [--check | --offline]'
}
[[ $# -le 1 ]] || { usage >&2; exit 2; }
case ${1:-} in
    --check|'') ;;
    --offline) export CARGO_NET_OFFLINE=true ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
esac
[[ $(uname -sm) == 'Linux x86_64' ]] || { echo 'Linux x86_64 required.' >&2; exit 1; }
for file in Cargo.toml Cargo.lock steamvr-driver/driver_pico_linux.cpp fetch-pinned.sh; do
    [[ -s $file ]] || { echo "Missing project file: $file" >&2; exit 1; }
done
missing=()
for cmd in cargo rustc "${CC:-cc}" "${CXX:-c++}" clang++ ld.lld ar readelf pkg-config \
    wayland-scanner curl tar gzip xz sha256sum find realpath install mktemp; do
    command -v "$cmd" >/dev/null || missing+=("$cmd")
done
if (( ${#missing[@]} )); then
    printf 'Missing tools: %s\nSee BUILD.md for distribution packages.\n' "${missing[*]}" >&2
    exit 1
fi
pkg-config --print-errors --exists wayland-client libswscale libavutil egl gl glx x11
printf '#include <linux/input-event-codes.h>\n' | "${CC:-cc}" -std=c17 -x c -fsyntax-only -
printf '#include <charconv>\n' | "${CXX:-c++}" -std=c++17 -x c++ -fsyntax-only -
rust_version=$(rustc --version)
echo "$rust_version"
cargo --version
if [[ ! $rust_version =~ ^rustc[[:space:]]+([0-9]+)\.([0-9]+) ]] ||
   (( BASH_REMATCH[1] < 1 || (BASH_REMATCH[1] == 1 && BASH_REMATCH[2] < 88) )); then
    echo 'Rust 1.88+ required for let chains in the 2024 edition.' >&2
    exit 1
fi
echo 'Build tools and native headers found. GPU encoding is a separate runtime check.'
if [[ ${1:-} == --check ]]; then exit 0; fi

export CARGO_PROFILE_RELEASE_OPT_LEVEL=2
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/target}"
if [[ -z ${RUSTFLAGS+x} && -z ${CARGO_ENCODED_RUSTFLAGS+x} ]]; then
    # Cargo's encoded form also preserves spaces in checkout and home paths.
    CARGO_ENCODED_RUSTFLAGS=$(printf '%s\037%s' "--remap-path-prefix=$PWD=/build/linuxvr" \
        "--remap-path-prefix=${CARGO_HOME:-$HOME/.cargo}=/build/cargo")
    export CARGO_ENCODED_RUSTFLAGS
fi
cargo build --locked --release --bin pico-connect-linux
cargo test --quiet --locked --release --lib --bins
bash ./rebuild-driver.sh
bash ./screen/build.sh
bash ./pointer/build.sh
bash ./desktop/build.sh

# Finish all five builds before replacing any existing binary.
mkdir -p ../app/bin
stage=$(mktemp -d ../app/bin/.build.XXXXXXXX)
trap 'rm -rf -- "$stage"' EXIT
install -m755 "$CARGO_TARGET_DIR/release/pico-connect-linux" "$stage/pbs-wlan"
install -m755 steamvr-driver/build/driver_pico_linux.so screen/build/pbs-screen \
    pointer/build/pbs-pointer desktop/build/pbs-desktop-overlay "$stage/"
for file in "$stage"/*; do mv -fT -- "$file" "../app/bin/${file##*/}"; done
echo 'Linux VR build complete.'
