#!/usr/bin/env bash
# Build AIKB 2.0 Milestone 0 Linux bundle (system Python + pywebview GTK/WebKit2GTK).
# Usage:
#   scripts/linux/build_linux.sh [--version 0.1.0-m0] [--gui gtk|qt] [--python python3] [--dry-run]
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
APP_VERSION="0.1.0-m0"
FORMAT_VERSION="2.0-pilot"
GUI_BACKEND="gtk"
PYTHON_BIN="${PYTHON_BIN:-python3}"
DRY_RUN=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --version) APP_VERSION="$2"; shift 2 ;;
    --format-version) FORMAT_VERSION="$2"; shift 2 ;;
    --gui) GUI_BACKEND="$2"; shift 2 ;;
    --python) PYTHON_BIN="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help)
      sed -n '2,4p' "$0"
      exit 0
      ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

ARCH="$(uname -m)"
HOST_OS="$(uname -s)"
ARCHIVE_NAME="AIKB-${APP_VERSION}-linux-${ARCH}.tar.gz"

if [[ "$DRY_RUN" -eq 1 ]]; then
  cat <<EOF
{"status":"dry_run","host_os":"${HOST_OS}","arch":"${ARCH}","app_version":"${APP_VERSION}","format_version":"${FORMAT_VERSION}","gui_backend":"${GUI_BACKEND}","spec":"${ROOT_DIR}/AIKB-linux.spec","archive":"${ROOT_DIR}/dist/${ARCHIVE_NAME}"}
EOF
  exit 0
fi

if [[ "$HOST_OS" != "Linux" ]]; then
  echo "ERROR: build_linux.sh requires a Linux host (detected: ${HOST_OS}). Use --dry-run to inspect build plan." >&2
  exit 1
fi

cd "$ROOT_DIR"

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "ERROR: ${PYTHON_BIN} not found on PATH." >&2
  exit 1
fi

PY_VER="$("$PYTHON_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
if [[ "$PY_VER" != "3.12" && "$PY_VER" != "3.14" ]]; then
  echo "WARNING: Milestone 0 pilot targets Python 3.12 or 3.14; detected ${PY_VER}." >&2
fi

VENV_DIR="${ROOT_DIR}/.venv-linux"
if [[ ! -x "${VENV_DIR}/bin/pyinstaller" ]]; then
  echo "ERROR: ${VENV_DIR}/bin/pyinstaller not found. Prepare offline/local venv with requirements.txt first." >&2
  exit 1
fi

rm -rf "${ROOT_DIR}/build" "${ROOT_DIR}/dist/AIKB" "${ROOT_DIR}/dist/${ARCHIVE_NAME}" "${ROOT_DIR}/dist/${ARCHIVE_NAME}.sha256"

AIKB_LINUX_GUI="$GUI_BACKEND" "${VENV_DIR}/bin/pyinstaller" \
  --noconfirm \
  --clean \
  "${ROOT_DIR}/AIKB-linux.spec"

BUNDLE_DIR="${ROOT_DIR}/dist/AIKB"

# Write bundle manifest and checksums for update/repair verification
"$PYTHON_BIN" - "$BUNDLE_DIR" "$APP_VERSION" "$FORMAT_VERSION" "$GUI_BACKEND" "$ARCH" "$PY_VER" <<'PY'
import hashlib, json, sys
from pathlib import Path

bundle = Path(sys.argv[1])
app_ver, fmt_ver, gui, arch, py_ver = sys.argv[2:7]
files = {}
for p in sorted(bundle.rglob("*")):
    if p.is_file() and p.name != "aikb-manifest.json":
        rel = p.relative_to(bundle).as_posix()
        files[rel] = hashlib.sha256(p.read_bytes()).hexdigest()

manifest = {
    "app_name": "AIKB",
    "app_version": app_ver,
    "format_version": fmt_ver,
    "gui_backend": gui,
    "arch": arch,
    "python_version": py_ver,
    "baselines": ["ubuntu-24.04", "fedora-44"],
    "signing_status": "unsigned-m0-pilot",
    "files": files,
}
(bundle / "aikb-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
PY

tar -C "${ROOT_DIR}/dist" -czf "${ROOT_DIR}/dist/${ARCHIVE_NAME}" "AIKB"
if command -v sha256sum >/dev/null 2>&1; then
  (cd "${ROOT_DIR}/dist" && sha256sum "${ARCHIVE_NAME}" > "${ARCHIVE_NAME}.sha256")
else
  (cd "${ROOT_DIR}/dist" && shasum -a 256 "${ARCHIVE_NAME}" > "${ARCHIVE_NAME}.sha256")
fi

echo "Built bundle: ${BUNDLE_DIR}"
echo "Archive:      ${ROOT_DIR}/dist/${ARCHIVE_NAME}"
echo "Checksum:     ${ROOT_DIR}/dist/${ARCHIVE_NAME}.sha256"
