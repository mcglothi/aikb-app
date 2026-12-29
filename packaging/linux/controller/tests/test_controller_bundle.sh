#!/usr/bin/env bash
set -euo pipefail
bundle="${1:-dist/controller}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/bin" "$tmp/home" "$tmp/package with spaces"
for tool in bash dirname cat; do ln -s "$(command -v "$tool")" "$tmp/bin/$tool"; done
cp -a "$bundle"/. "$tmp/package with spaces/"
cd "$tmp"
run_ctl() {
  env -i HOME="$tmp/home" PATH="$tmp/bin" PYTHON_BIN=/missing "$tmp/package with spaces/aikb-linux-ctl.sh" "$@"
}
run_ctl --help | grep 'Usage:'
run_ctl status | grep '"status": "not_installed"'
if run_ctl unknown; then exit 1; else test "$?" = 2; fi
for v in 1 2; do
  mkdir "$v"
  printf '#!/bin/sh\necho %s\n' "$v" > "$v/AIKB"
  chmod +x "$v/AIKB"
  digest=$(shasum -a 256 "$v/AIKB" | awk '{print $1}')
  printf '{"app_name":"AIKB","app_version":"%s","format_version":"2.0-pilot","files":{"AIKB":"%s"}}\n' "$v" "$digest" > "$v/aikb-manifest.json"
done
base="$tmp/home/.local/share"
app="$base/aikb-app/current/AIKB"
mkdir -p "$base/aikb-data"
echo preference > seed
cp seed "$base/aikb-data/note.md"
run_ctl install --bundle "$tmp/1" > install.log
cmp "$app" 1/AIKB
if run_ctl update --bundle "$tmp/2" --simulate-failure > rollback.log; then exit 1; else test "$?" = 4; fi
grep '"status": "rolled_back"' rollback.log
cmp "$app" 1/AIKB
run_ctl update --bundle "$tmp/2" > update.log
cmp "$app" 2/AIKB
echo damaged > "$app"
run_ctl repair --bundle "$tmp/2" > repair.log
cmp "$app" 2/AIKB
run_ctl uninstall > uninstall.log
test ! -e "$app"
cmp seed "$base/aikb-data/note.md"
echo "Synthetic lifecycle and preservation passed"
