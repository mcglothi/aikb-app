#!/usr/bin/env bash
# Build on the target OS and architecture.
#
# The controller is frozen as a PyInstaller *onedir* bundle without PyGObject/GTK:
# - one process, so a SIGKILL cannot orphan a child that keeps mutating the install
#   (onefile runs a bootloader parent plus a Python child);
# - nothing is unpacked to TMPDIR per run, so a full or noexec TMPDIR does not
#   matter and killed runs leave no _MEI* directories behind;
# - preflight probes the system WebKit2GTK stack (what the app loads) instead of
#   a GTK copy bundled into the controller.
set -euo pipefail
cd "$(dirname "$0")/../.."
out="${1:-dist/controller}"
mkdir -p "$out"
out="$(cd "$out" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
src=scripts/linux/aikb-linux-ctl.sh
# Freeze only the Python heredoc. Keep the original shell parser and defaults.
grep -q '^exec .*<<.PY.$' "$src"
test "$(tail -1 "$src")" = PY
sed '1,/^exec .*<<.PY.$/d; $d; /sys.path.insert(0, root_dir)/d' "$src" > "$tmp/aikb-controller.py"
grep -q 'from src.linux_runtime import' "$tmp/aikb-controller.py"
excludes=()
for m in gi cairo webview PyQt5 PyQt6 PySide6 qtpy tkinter _tkinter unittest pydoc_data lib2to3 \
         sqlite3 _sqlite3 xmlrpc http.server email.mime curses readline ssl _ssl \
         _hashlib _decimal decimal bz2 _bz2 lzma _lzma; do
  excludes+=(--exclude-module "$m")
done
"${PYTHON_BIN:-python3}" -m PyInstaller --onedir --clean --noconfirm --strip \
  --paths "$PWD" --specpath "$tmp" --workpath "$tmp/build" --distpath "$tmp/dist" \
  "${excludes[@]}" "$tmp/aikb-controller.py"
# Refuse a bundle that still carries GTK/GI (would shadow the system probe).
if find "$tmp/dist/aikb-controller" \( -name '_gi*.so' -o -name 'libgtk-3*' -o -name '*.typelib' \) | grep -q .; then
  echo "controller bundle unexpectedly contains GI/GTK" >&2
  exit 1
fi
find "$out" -mindepth 1 -delete
cp -a "$tmp/dist/aikb-controller/." "$out/"
sed -e '/^PYTHON_BIN=/d' -e '/^exec /{
s|"$PYTHON_BIN" - |"$SCRIPT_DIR/aikb-controller" |
s/ <<.*//
q
}' "$src" > "$out/aikb-linux-ctl.sh"
chmod +x "$out/aikb-linux-ctl.sh"
(cd "$out" && find . -type f ! -name controller.sha256 -print0 | LC_ALL=C sort -z | xargs -0 sha256sum > controller.sha256)
