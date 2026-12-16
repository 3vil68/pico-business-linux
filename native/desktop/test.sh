#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# The initial build supplies the pinned SDK header. Tests only run the formatter.
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -f build/include/openvr.h ]]; then
    bash ./build.sh
fi
printf '%s  %s\n' 1e6ed57199896cc1f7c5484e50fa18955e97be15be690beb28d998c877ead7fd build/include/openvr.h | sha256sum --check
export TMPDIR="$PWD/build"
"${CXX:-c++}" -std=c++17 -O2 -Wall -Wextra -Wpedantic -Werror \
    -isystem build/include -ffunction-sections -fdata-sections -Wl,--gc-sections \
    test_pointer.cpp -o build/test_pointer
./build/test_pointer
