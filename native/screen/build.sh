#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p build
xml=wlr-screencopy-unstable-v1.xml
wayland-scanner client-header "$xml" build/screencopy.h
wayland-scanner private-code "$xml" build/screencopy.c
read -r -a flags <<<"$(pkg-config --cflags --libs wayland-client libswscale libavutil)"
"${CC:-cc}" -std=c17 -O3 -Wall -Wextra -Wformat=2 -Wno-unused-parameter -fstack-protector-strong \
    -D_FORTIFY_SOURCE=2 -Ibuild pbs-screen.c build/screencopy.c "${flags[@]}" -o build/pbs-screen
