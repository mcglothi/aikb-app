#!/bin/bash
# build_rpm.sh TARBALL [OUT] - put a finished AIKB-<version>-linux-<arch>.tar.gz in a Fedora package, unchanged. Run it on Fedora, with rpm-build.
set -euo pipefail; T=$1; P=$(cd "$(dirname "$0")" && pwd); OUT=${2:-$P/out}; mkdir -p "$OUT"
N=$(basename "$T" .tar.gz); ARCH=${N##*-linux-}; V=${N#AIKB-}; V=${V%-linux-*}
g(){ "$@"; }
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT; export W
g bash -c 'mkdir -p $W/app $W/top'
g bash -c 'tar -xzf - -C $W/app' < "$T"; g bash -c 'cat > $W/aikb.spec' < "$P/aikb.spec"
F="$OUT/AIKB-$V-fedora-$ARCH.rpm"; rm -f "$F"
g bash -c "set -o pipefail; rpmbuild -bb --target $ARCH --define '_topdir $W/top' --define 'app_version ${V/-/\~}' --define 'app_folder $W/app/AIKB' $W/aikb.spec 2>&1 | tail -4 >&2 && cat $W/top/RPMS/$ARCH/*.rpm" > "$F.part"; mv "$F.part" "$F"
ls -la "$F"
