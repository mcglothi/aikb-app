#!/bin/bash
# Build the AIKB app for macOS (Apple Silicon).
# usage: AIKB_BUILD_VENV=/path/to/venv build.sh   -> an unsigned build in out/<version>
#        SIGN=1 AIKB_SIGN_ID="Developer ID Application: ..." AIKB_NOTARY_PROFILE=... build.sh   -> signed and notarized
set -euo pipefail
if [ -n "${AIKB_BUILD_VENV:-}" ]; then AIKB_BUILD_VENV=$(cd "$AIKB_BUILD_VENV" && pwd); fi  # before the folder changes
cd "$(dirname "$0")"; H=$PWD; RC=$(cd ../.. && pwd)
SIGN=${SIGN:-0}
if [ "$SIGN" = 1 ]; then ID=${AIKB_SIGN_ID:?}; NOTARY=${AIKB_NOTARY_PROFILE:?}; fi
VENV=${AIKB_BUILD_VENV:?Name the Python environment to build with}
"$VENV/bin/python" -c "import numpy, onnxruntime, tokenizers, truststore" || { echo "Install the RC requirements, including the semantic runtime" >&2; exit 1; }
V=$(PYTHONPATH=$RC/app "$VENV/bin/python" -c 'import aikb_app; print(aikb_app.VERSION)')
BID=$(PYTHONPATH=$RC/app "$VENV/bin/python" -c 'import aikb_app; print(aikb_app.BUNDLE_ID)')
O=$H/out/$V; B=$H/build; command rm -rf "$O" "$B"; mkdir -p "$O" "$B"
cd "$B"
# Python's own build settings name the folder it is installed in, which is the builder's home folder with uv.
mkdir -p "$B/clean"
"$VENV/bin/python" - "$B/clean" <<'PY'
import importlib, pathlib, re, sys, sysconfig
found = pathlib.Path(importlib.import_module(sysconfig._get_sysconfigdata_name()).__file__)
text = re.sub(re.escape(str(pathlib.Path.home())) + r"(?![\w.-])", "/usr/local", found.read_text())
(pathlib.Path(sys.argv[1]) / found.name).write_text(text)
PY
"$VENV/bin/pyinstaller" --noconfirm --clean --windowed --name AIKB --icon "$RC/packaging/icons/aikb.icns" \
  --osx-bundle-identifier "$BID" --paths "$B/clean" --paths "$RC/app" \
  --add-data "$RC/app/aikb_app/ui:aikb_app/ui" \
  --collect-submodules aikb_app --hidden-import webview.platforms.cocoa \
  --exclude-module tkinter --exclude-module pytest \
  "$RC/packaging/aikb_entry.py" >"$O/pyinstaller.log" 2>&1
APP=$B/dist/AIKB.app
"$VENV/bin/python" -B "$RC/packaging/licenses.py" "$B/build/AIKB" "$APP/Contents/Resources/LICENSES.txt" | tee "$O/licenses.log"
OLDEST=14.0  # Homebrew's Python only runs on the macOS it was built on: build with one from python.org or uv
TOO_NEW=$(find "$APP" -type f -print0 | while IFS= read -r -d '' f; do
  if ! file -b "$f" | grep -q Mach-O; then continue; fi
  need=$(otool -arch all -l "$f" | awk '/LC_BUILD_VERSION/{b=1} b&&$1=="minos"{print $2;b=0} /LC_VERSION_MIN_MACOSX/{v=1} v&&$1=="version"{print $2;v=0}' | sort -V | tail -1)
  if [ -z "$need" ] || [ "$(printf '%s\n%s\n' "$need" "$OLDEST" | sort -V | tail -1)" != "$OLDEST" ]; then echo "${need:-unknown} ${f#"$APP"/}"; fi
done)
if [ -n "$TOO_NEW" ]; then echo "These parts do not run on macOS $OLDEST:" >&2; echo "$TOO_NEW" | head -5 >&2; echo "($(echo "$TOO_NEW" | wc -l | tr -d ' ') in all)" >&2; exit 1; fi
SHORT=${V%%-*}
plutil -replace CFBundleShortVersionString -string "$SHORT" "$APP/Contents/Info.plist"
plutil -replace CFBundleVersion -string "$SHORT" "$APP/Contents/Info.plist"
plutil -replace CFBundleDisplayName -string "AIKB" "$APP/Contents/Info.plist"
plutil -replace LSMinimumSystemVersion -string "$OLDEST" "$APP/Contents/Info.plist"
plutil -replace NSHumanReadableCopyright -string "AIKB $V" "$APP/Contents/Info.plist"
# macOS 26 and newer draw the icon from its layers, also tinted, dark and clear. Older ones use aikb.icns.
xcrun actool "$RC/packaging/icons/AIKB.icon" --compile "$B" --platform macosx --minimum-deployment-target "$OLDEST" --app-icon AIKB \
  --output-partial-info-plist "$B/icon.plist" --output-format human-readable-text >"$O/actool.log" 2>&1
cp "$B/Assets.car" "$APP/Contents/Resources/Assets.car"
plutil -replace CFBundleIconName -string AIKB "$APP/Contents/Info.plist"
"$VENV/bin/python" -B "$H/no_home_path.py" "$APP" "$HOME"  # before Apple gets it
if [ "$SIGN" = 1 ]; then
  find "$APP" -type f -print0 | while IFS= read -r -d '' f; do
    if file -b "$f" | grep -q Mach-O; then printf '%s\t%s\n' "$(awk -F/ '{print NF}' <<<"$f")" "$f"; fi
  done | sort -rn | cut -f2- | while IFS= read -r f; do codesign --force --options runtime --timestamp -s "$ID" "$f"; done
  find "$APP" -name "*.framework" -type d ! -path "*/Resources/*" -print0 | while IFS= read -r -d '' fw; do codesign --force --options runtime --timestamp -s "$ID" "$fw"; done
  codesign --force --options runtime --timestamp -s "$ID" "$APP"
  codesign --verify --strict --deep "$APP"
  ditto -c -k --keepParent "$APP" "$O/submit.zip"
  xcrun notarytool submit "$O/submit.zip" --keychain-profile "$NOTARY" --wait > "$O/notary.txt" 2>&1
  grep -q "status: Accepted" "$O/notary.txt"
  xcrun stapler staple "$APP" >/dev/null
  spctl --assess --type execute "$APP"
  command rm -f "$O/submit.zip"
fi
ZIP="$O/AIKB-$V-macos-arm64.zip"
T=$(mktemp -d); trap 'command rm -rf "$T" "$ZIP"' EXIT  # a package that fails a check is not kept
# Without the Mac's extra attributes: macOS 14 leaves those of links behind as ._ files, and then calls the app damaged.
ditto -c -k --norsrc --noextattr --keepParent "$APP" "$ZIP"
NAMES=$(unzip -Z1 "$ZIP")
if grep -E '(^|/)\._' <<<"$NAMES" >&2; then echo "The zip has files that make macOS 14 call AIKB damaged." >&2; exit 1; fi
ditto -x -k "$ZIP" "$T"  # what people will get
"$VENV/bin/python" -B "$H/no_home_path.py" "$T/AIKB.app" "$HOME"
if [ "$SIGN" = 1 ]; then codesign --verify --deep --strict "$T/AIKB.app"; xcrun stapler validate -q "$T/AIKB.app"; fi
(cd "$O" && shasum -a 256 "$(basename "$ZIP")" > SHA256SUMS)
trap - EXIT; command rm -rf "$T"
du -sh "$APP" | cut -f1 > "$O/app-size.txt"
echo "built $ZIP ($(cat "$O/app-size.txt")) $(grep -m1 ' id:' "$O/notary.txt" 2>/dev/null || echo unsigned)"
