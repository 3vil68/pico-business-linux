#!/usr/bin/env bash
# Standalone OpenVR driver build. No root, driver loading, registration or tests.
set -euo pipefail
cd -- "$(dirname -- "$0")"
source ./fetch-pinned.sh
[[ $(uname -sm) == "Linux x86_64" ]] || { echo "Linux x86_64 required" >&2; exit 1; }
source_dir="$PWD/steamvr-driver"
[[ -r "$source_dir/driver_pico_linux.cpp" ]] || { echo 'Place this script beside the steamvr-driver source directory.' >&2; exit 1; }
mkdir -p "$source_dir/build"
work=$(mktemp -d "$source_dir/build/.sdk.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir -p debian11 include/openvr include/vulkan-sdk
fetch_pinned 1036efe998d63e82d1d3db2b32a2f58df4a8eeaf5280f50aaf28220ff60a40ab include/openvr/openvr_driver.h https://raw.githubusercontent.com/ValveSoftware/openvr/v2.15.6/headers/openvr_driver.h
fetch_pinned 4a078be12bef21cfebc09d878b77a63cff9d68f899254a0b00d0e37ef73e7f7e vulkan-headers.tar.gz https://codeload.github.com/KhronosGroup/Vulkan-Headers/tar.gz/refs/tags/vulkan-sdk-1.4.363.0
tar -xzf vulkan-headers.tar.gz --strip-components=1 -C include/vulkan-sdk
# Debian 11 sysroot + Debian 12 UAPI headers. SHA256s from signed Debian indices.
# The snapshot ID is only a fallback URL. Both copies must pass the same SHA-256 check.
while read -r digest snapshot file; do
    fetch_pinned "$digest" package.deb "https://deb.debian.org/debian/$file" "https://snapshot.debian.org/file/$snapshot"
    ar p package.deb data.tar.xz | tar -xJ -C debian11
done <<'PACKAGES'
3b711374092b84e732c4e73cf33e02cff02e34a5f105eb6467de8d9038e4cd9d  05e07b275ad1178684b09859821539acb980a083  pool/main/g/gcc-10/libgcc-10-dev_10.2.1-6_amd64.deb
e478f2709d8474165bb664de42e16950c391f30eaa55bc9b3573281d83a29daf  d6a30a2c427e823fcac253c242e4272401cc61a6  pool/main/g/gcc-10/libgcc-s1_10.2.1-6_amd64.deb
20b1f56863dcc5f187d6cb53b2aa6149bd013be4ec67e10c2c31a22fda619a01  275a115b3af7f2199d603dfe438dda40eb85441b  pool/main/g/gcc-10/libstdc++-10-dev_10.2.1-6_amd64.deb
5c155c58935870bf3b4bfe769116841c0d286a74f59eccfd5645693ac23f06b1  42e21c88d004a132a073a2c56934370eaab32de2  pool/main/g/gcc-10/libstdc++6_10.2.1-6_amd64.deb
05f7264da867b37f4c5ce49266b558ea1e81e05a9464f623152fca70f3550282  84c5fd1eeabd70587ec248cd834edf6a59e8cc22  pool/main/g/glibc/libc6_2.31-13+deb11u11_amd64.deb
e7f7b45d9c5cfcf37609f0b6efd3c645272c812144703af89dfd32218fcb0fd3  093848befe7de904c77d6b3db37a4d0d810e8110  pool/main/g/glibc/libc6-dev_2.31-13+deb11u11_amd64.deb
8bb258735b9dffbb111da778ebdd024750878e435ffd9dfcadcb6762ede6b4cf  c3fd80759d1d4960ded82b89e02c433664d72959  pool/main/l/linux/linux-libc-dev_6.1.176-1_amd64.deb
PACKAGES
# Make absolute symlinks refer to the extracted libraries.
while IFS= read -d '' -r f; do
    dest=$(readlink "$f")
    if [[ -e "$PWD/debian11$dest" ]]; then
        ln -sfn "$(realpath --relative-to="$(dirname "$f")" "$PWD/debian11$dest")" "$f"
    fi
done < <(find debian11 -type l -lname '/*' -print0)
clang++ --target=x86_64-linux-gnu --sysroot="$PWD/debian11" --gcc-toolchain="$PWD/debian11/usr" -fuse-ld=lld \
    -O2 -std=c++20 -fPIC -shared -fvisibility=hidden -Iinclude/openvr -Iinclude/vulkan-sdk/include \
    "$source_dir/driver_pico_linux.cpp" -lpthread -ldl -Wl,-z,defs,-z,relro,-z,now -o driver_pico_linux.so
readelf --dyn-syms -W driver_pico_linux.so | grep -E 'GLOBAL.*DEFAULT.*HmdDriverFactory$'
if readelf -dW driver_pico_linux.so | grep -E 'RPATH|RUNPATH'; then echo 'Unexpected RPATH/RUNPATH' >&2; exit 1; fi
if [[ ${VERBOSE:-0} == 1 ]]; then readelf --version-info driver_pico_linux.so | grep 'Name:' | sort -Vk3; fi
mv driver_pico_linux.so "$source_dir/build/driver_pico_linux.so"
sha256sum "$source_dir/build/driver_pico_linux.so"
