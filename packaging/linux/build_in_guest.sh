#!/usr/bin/env bash
# Run on the Linux system to build for. Builds AIKB-<ver>-linux-<arch>.tar.gz from the RC tree in $1.
# usage: build_in_guest.sh <rc-root> <venv>
set -euo pipefail
RC="$1"; VENV="$2"; export AIKB_RC_ROOT="$RC"
"$VENV/bin/python" -c "import numpy, onnxruntime, tokenizers, truststore" || { echo "Install packaging/requirements-semantic.txt in the build venv" >&2; exit 1; }
cd "$RC/packaging/linux"
V=$("$VENV/bin/python" -c "import sys; sys.path.insert(0,'$RC/app'); import aikb_app; print(aikb_app.VERSION)")
ARCH=$(uname -m); OUT="$RC/packaging/linux/out"; mkdir -p "$OUT"; rm -rf build dist
"$VENV/bin/pyinstaller" --noconfirm --clean AIKB-linux.spec > "$OUT/pyinstaller-$ARCH.log" 2>&1
B=dist/AIKB
"$VENV/bin/python" -B ../licenses.py build/AIKB-linux "$B/_internal/LICENSES.txt" | tee "$OUT/licenses-$ARCH.log"
# installer: the renamed, kill-tested M0 controller, frozen so the user needs no python3
( cd controller && PATH="$VENV/bin:$PATH" PYTHON_BIN="$VENV/bin/python" bash scripts/linux/build_controller.sh "$RC/packaging/linux/build/installer" > "$OUT/controller-$ARCH.log" 2>&1 )
cp -a build/installer "$B/installer"; cp install.sh "$B/install.sh"; chmod +x "$B/install.sh"
cp ../icons/aikb.png "$B/aikb.png"
"$VENV/bin/python" - "$B" "$V" "$ARCH" <<'PY'
import hashlib, json, sys
from pathlib import Path
b, v, arch = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
files = {p.relative_to(b).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
         for p in sorted(b.rglob("*")) if p.is_file() and p.name != "aikb-manifest.json"}
(b / "aikb-manifest.json").write_text(json.dumps({"app_name": "AIKB", "app_version": v, "format_version": "2",
    "gui_backend": "gtk", "arch": arch, "python_version": "%d.%d" % sys.version_info[:2],
    "baselines": ["ubuntu-24.04", "fedora-44"], "signing_status": "unsigned-rc", "files": files}, indent=2) + "\n")
PY
T="$OUT/AIKB-$V-linux-$ARCH.tar.gz"
tar --owner=0 --group=0 --numeric-owner -C dist -czf "$T" AIKB
( cd "$OUT" && sha256sum "$(basename "$T")" > "$(basename "$T").sha256" )
du -sm "$B" | cut -f1 > "$OUT/size-$ARCH.txt"
echo "built $T ($(cat "$OUT/size-$ARCH.txt") MiB unpacked)"
