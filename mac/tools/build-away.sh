#!/bin/bash
# build-away.sh — Away from home inside the apps: the library that puts the
# Mac player, the iPhone app and the Apple TV app on their owner's own
# Tailscale network (Vendor/Away/include/KrevonAway.h says what it does).
#
#   tools/build-away.sh [macos] [ios] [iossim] [tvos] [tvossim]     default: all five
#   tools/build-away.sh xros xrossim     the Vision Pro and its simulator, by name
#
# Built from the server code's away/applelib (Go; the module and its pinned
# versions are the server's away/go.mod and go.sum), as a C archive per
# platform:
#
#   Vendor/Away/macos/libkrevonaway.a     arm64 + x86_64, macOS 15.0
#   Vendor/Away/ios/libkrevonaway.a       arm64, iOS 18.0
#   Vendor/Away/iossim/libkrevonaway.a    arm64, the iPhone simulator
#   Vendor/Away/tvos/libkrevonaway.a      arm64, tvOS 18.0
#   Vendor/Away/tvossim/libkrevonaway.a   arm64, the Apple TV simulator
#   Vendor/Away/xros/libkrevonaway.a      arm64, visionOS 2.0
#   Vendor/Away/xrossim/libkrevonaway.a   arm64, the Vision Pro simulator
#
# The archives are not kept in the repository (tens of megabytes each, new
# with every version of Tailscale's library): run this once on a Mac that
# builds the apps, and again when the server's away/ changes. The Xcode
# projects link -lkrevonaway from these folders.
#
# Needs Go (the version the server's away/go.mod names), Xcode, and the
# server code checkout (Server/code-repo.sh finds it). Go for iOS takes the
# platform from the C compiler it is given, so the tvOS archives come out
# as tvOS by themselves.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
# shellcheck source=/dev/null
. "$ROOT/Server/code-repo.sh"
SRC="$REPO/away"
[ -f "$SRC/applelib/lib.go" ] || { echo "ERROR: $SRC/applelib is not there (an older server checkout?)" >&2; exit 1; }
command -v go > /dev/null || { echo "ERROR: Go is not on the PATH" >&2; exit 1; }
TAGS="$(sed -n 's/^TAGS="\(.*\)"$/\1/p' "$SRC/build.sh")"
[ -n "$TAGS" ] || { echo "ERROR: the build tags were not found in $SRC/build.sh" >&2; exit 1; }
# The version a device shows in its owner's Tailscale device list: the
# library's own, stamped as the server's away/build.sh stamps it (that
# script says why), and nothing of the checkout it was built in.
TS_VERSION="$(cd "$SRC" && go list -m -f '{{.Version}}' tailscale.com)"
TS_VERSION="${TS_VERSION#v}"
[ -n "$TS_VERSION" ] || { echo "ERROR: the Tailscale library's version was not found in $SRC/go.mod" >&2; exit 1; }
LDFLAGS="-s -w -X tailscale.com/version.longStamp=$TS_VERSION -X tailscale.com/version.shortStamp=$TS_VERSION"
OUT="$ROOT/Vendor/Away"
WORK="$(mktemp -d -t krevon-away)"
trap 'rm -rf "$WORK"' EXIT

one() {   # one <out.a> <GOOS> <GOARCH> <sdk> <clang target>
    local out="$1" goos="$2" goarch="$3" sdk="$4" target="$5" sdkpath
    sdkpath="$(xcrun --sdk "$sdk" --show-sdk-path)"
    ( cd "$SRC" && GOOS="$goos" GOARCH="$goarch" CGO_ENABLED=1 \
        CC="$(xcrun --sdk "$sdk" -f clang)" \
        CGO_CFLAGS="-isysroot $sdkpath -target $target" \
        CGO_LDFLAGS="-isysroot $sdkpath -target $target" \
        go build -trimpath -buildvcs=false -tags "$TAGS" -ldflags "$LDFLAGS" -buildmode=c-archive -o "$out" ./applelib )
}

build() {
    local what="$1"
    mkdir -p "$OUT/$what"
    case "$what" in
        macos)
            one "$WORK/arm64.a" darwin arm64 macosx arm64-apple-macos15.0
            one "$WORK/x86_64.a" darwin amd64 macosx x86_64-apple-macos15.0
            lipo -create "$WORK/arm64.a" "$WORK/x86_64.a" -output "$OUT/macos/libkrevonaway.a" ;;
        ios)     one "$OUT/ios/libkrevonaway.a" ios arm64 iphoneos arm64-apple-ios18.0 ;;
        iossim)  one "$OUT/iossim/libkrevonaway.a" ios arm64 iphonesimulator arm64-apple-ios18.0-simulator ;;
        tvos)    one "$OUT/tvos/libkrevonaway.a" ios arm64 appletvos arm64-apple-tvos18.0 ;;
        tvossim) one "$OUT/tvossim/libkrevonaway.a" ios arm64 appletvsimulator arm64-apple-tvos18.0-simulator ;;
        xros)    one "$OUT/xros/libkrevonaway.a" ios arm64 xros arm64-apple-xros2.0 ;;
        xrossim) one "$OUT/xrossim/libkrevonaway.a" ios arm64 xrsimulator arm64-apple-xros2.0-simulator ;;
        *) echo "usage: build-away.sh [macos] [ios] [iossim] [tvos] [tvossim] [xros] [xrossim]" >&2; exit 2 ;;
    esac
    rm -f "$OUT/$what"/*.h
    echo "==> [away] $what: $(du -h "$OUT/$what/libkrevonaway.a" | cut -f1)"
}

[ $# -gt 0 ] || set -- macos ios iossim tvos tvossim
for what in "$@"; do build "$what"; done
git -C "$REPO" rev-parse HEAD > "$OUT/.built-from" 2>/dev/null || true
