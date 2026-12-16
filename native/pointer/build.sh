#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p build
export TMPDIR="$PWD/build"
# Vendored unmodified from https://gitlab.freedesktop.org/wlroots/wlr-protocols/-/raw/master/unstable/wlr-virtual-pointer-unstable-v1.xml
xml=wlr-virtual-pointer-unstable-v1.xml
wayland-scanner client-header "$xml" build/virtual-pointer.h
wayland-scanner private-code "$xml" build/virtual-pointer.c
flags=(-std=c17 -O2 -Wall -Wextra -Wformat=2 -Wno-unused-parameter -fstack-protector-strong -D_FORTIFY_SOURCE=2 -Ibuild)
read -r -a client <<<"$(pkg-config --cflags --libs wayland-client)"
"${CC:-cc}" "${flags[@]}" pbs-pointer.c build/virtual-pointer.c "${client[@]}" -o build/pbs-pointer
if [[ ${1:-} == --test ]]; then
    ulimit -c 0
    wayland-scanner server-header "$xml" build/virtual-pointer-server.h
    read -r -a server <<<"$(pkg-config --cflags --libs wayland-server)"
    "${CC:-cc}" "${flags[@]}" test-pointer.c build/virtual-pointer.c "${server[@]}" -o build/test-pointer
    env -i PATH=/usr/bin XDG_RUNTIME_DIR="$PWD/build" WAYLAND_DISPLAY=absent build/test-pointer
fi
