#!/bin/sh
# Builds krevon-away (Away from home: the server on its owner's Tailscale
# network; main.go) for this machine, or for GOOS/GOARCH when they are set.
#
#   away/build.sh [output file]        default: away/bin/krevon-away(.exe)
#
# Needs Go (the version go.mod names) and the network once, for the modules
# go.sum pins. No C compiler: it is a plain Go program (CGO off), one file
# with nothing to install beside it.
#
# Left out of Tailscale's library, by its own build tags: the upload of its
# diagnostic logs to Tailscale (ts_omit_logtail; main.go says so at run time
# as well) and the parts a server passing web requests has no use for (file
# sharing, SSH, the web client, cloud and router integrations).
#
#   away/build.sh tvs <folder>
#
# The copies a server hands its Linux TVs (krevon/away_join.py: a TV has no
# such program of its own and takes its server's): <folder>/linux-amd64/
# and <folder>/linux-arm64/, each with krevon-away in it.
set -e
cd "$(dirname "$0")"
if [ "$1" = tvs ]; then
    case "$2" in /*) ;; *) echo "usage: build.sh tvs <folder, as a full path>" >&2; exit 2 ;; esac
    for arch in amd64 arm64; do
        GOOS=linux GOARCH=$arch sh ./build.sh "$2/linux-$arch/krevon-away"
    done
    exit 0
fi
TAGS="ts_omit_logtail,ts_omit_aws,ts_omit_kube,ts_omit_bird,ts_omit_tap,ts_omit_completion,ts_omit_taildrop,ts_omit_drive,ts_omit_webclient,ts_omit_ssh"
# The version a device shows in its owner's Tailscale device list: the
# library's own (the one go.mod names), stamped the way Tailscale's builds
# are. Unstamped, the library makes one up from the day and the state of
# the checkout it was built in ("1.106.5-dev20261213-dirty"). For the same
# reason nothing of that checkout goes into the file (-buildvcs=false): the
# same code gives the same file, whichever commit it is built at.
TS_VERSION="$(go list -m -f '{{.Version}}' tailscale.com)"
TS_VERSION="${TS_VERSION#v}"
[ -n "$TS_VERSION" ] || { echo "the Tailscale library's version was not found in go.mod" >&2; exit 1; }
LDFLAGS="-s -w -X tailscale.com/version.longStamp=$TS_VERSION -X tailscale.com/version.shortStamp=$TS_VERSION"
case "${GOOS:-$(go env GOOS)}" in windows) EXE=.exe ;; *) EXE= ;; esac
OUT="${1:-bin/krevon-away$EXE}"
mkdir -p "$(dirname "$OUT")"
CGO_ENABLED=0 go build -trimpath -buildvcs=false -tags "$TAGS" -ldflags "$LDFLAGS" -o "$OUT" .
echo "built $OUT"
