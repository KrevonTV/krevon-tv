#!/bin/bash
# test-music-track-keys.sh — compile and run the checks for
# Player/KrevonPlayer/MusicTrackKeys.swift (the project has no test
# target; these rules are pure Swift, so swiftc alone will do).
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$(mktemp -d)"
trap 'rm -rf "$OUT"' EXIT
# (top-level code has to be in a file called main.swift)
cp "$REPO/Player/Tests/MusicTrackKeysCheck.swift" "$OUT/main.swift"
xcrun swiftc -O -o "$OUT/check" \
    "$REPO/Player/KrevonPlayer/MusicTrackKeys.swift" "$OUT/main.swift"
"$OUT/check"
