#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Build-only. Does not launch OpenVR, query a display or install anything.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p build/include
export TMPDIR="$PWD/build"
header=build/include/openvr.h
sha=1e6ed57199896cc1f7c5484e50fa18955e97be15be690beb28d998c877ead7fd
if [[ ! -f $header ]]; then
    source ../fetch-pinned.sh
    fetch_pinned "$sha" "$header" https://raw.githubusercontent.com/ValveSoftware/openvr/v2.15.6/headers/openvr.h
fi
printf '%s  %s\n' "$sha" "$header" | sha256sum --check
"${CXX:-c++}" -std=c++17 -O2 -Wall -Wextra -Wpedantic -fPIE -pie -fstack-protector-strong \
    -isystem build/include desktop_overlay.cpp -Wl,-z,relro,-z,now -ldl -lEGL -lGL -lX11 \
    -o build/pbs-desktop-overlay
sha256sum build/pbs-desktop-overlay
