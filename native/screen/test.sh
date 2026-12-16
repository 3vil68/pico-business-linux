#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
./build.sh
wayland-scanner server-header wlr-screencopy-unstable-v1.xml build/screencopy-server.h
read -r -a flags <<<"$(pkg-config --cflags --libs wayland-server)"
"${CC:-cc}" -std=c17 -O2 -Wall -Wextra -Wno-unused-parameter -Ibuild tests/compositor.c build/screencopy.c "${flags[@]}" -o build/fake-wayland
python3 -B tests/check.py
