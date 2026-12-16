# SPDX-License-Identifier: AGPL-3.0-or-later
# Shared by the two OpenVR builds. A cached object is always rechecked.
sdk_cache="$(cd -- "$(dirname -- "$BASH_SOURCE")" && pwd -P)/target/sdk"

fetch_pinned() (
    set -euo pipefail
    local hash=$1 dest=$2 url tmp
    shift 2
    [[ $hash =~ ^[0-9a-f]{64}$ && $# -gt 0 ]] || exit 2
    mkdir -p -- "$sdk_cache"
    tmp=$(mktemp "$sdk_cache/.download.XXXXXXXX")
    trap 'rm -f -- "$tmp"' EXIT
    verify() { [[ $(sha256sum < "$1") == "$hash  -" ]]; }
    if [[ -f $sdk_cache/$hash ]] && verify "$sdk_cache/$hash"; then
        cp -- "$sdk_cache/$hash" "$dest"
    else
        if [[ ${CARGO_NET_OFFLINE:-false} == true ]]; then
            printf 'Offline: missing or invalid SDK cache entry %s\n' "$hash" >&2
            exit 1
        fi
        for url in "$@"; do
            printf 'Downloading %s\n' "$url" >&2
            if curl --disable --proto '=https' --proto-redir '=https' --retry 2 \
                --connect-timeout 15 --max-time 180 -fsSL "$url" -o "$tmp" && verify "$tmp"; then
                cp -- "$tmp" "$dest"
                mv -fT -- "$tmp" "$sdk_cache/$hash"
                break
            fi
            printf 'Download failed or SHA-256 mismatch for %s\n' "$url" >&2
        done
    fi
    if [[ ! -f $dest ]] || ! verify "$dest"; then
        printf 'No valid copy of %s (SHA-256 %s)\n' "$dest" "$hash" >&2
        exit 1
    fi
)
