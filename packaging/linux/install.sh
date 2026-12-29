#!/usr/bin/env bash
# AIKB for Linux: install, update, repair or uninstall this copy (per user, no sudo).
#   ./install.sh              install, or update an existing AIKB to this version
#   ./install.sh repair       put the installed copy back the way it shipped
#   ./install.sh uninstall    remove the app (your AIKB folder and notes are never touched)
#   ./install.sh status
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CTL="$HERE/installer/aikb-linux-ctl.sh"
cmd="${1:-auto}"; [[ $# -gt 0 ]] && shift
if [[ "$cmd" == auto ]]; then
  st="$("$CTL" status 2>/dev/null || true)"   # status exits non-zero when the install needs repair
  if grep -q '"installed": true' <<<"$st"; then cmd=update; else cmd=install; fi
fi
BIN="$HOME/.local/bin"; args=("$@"); for ((i=0; i<${#args[@]}; i++)); do [[ "${args[i]}" == --bin-dir ]] && BIN="${args[i+1]:-$BIN}"; done
rc=0
case "$cmd" in
  install|update) "$CTL" "$cmd" --bundle "$HERE" "$@" || rc=$? ;;
  repair) "$CTL" repair --bundle "$HERE" "$@" || rc=$? ;;
  uninstall|status) "$CTL" "$cmd" "$@" || rc=$? ;;
  *) sed -n '2,6p' "$0"; exit 2 ;;
esac
if [[ $rc -eq 0 && ( "$cmd" == install || "$cmd" == update ) ]]; then
  need=""; missing=0; need="$("$BIN/aikb" --missing-packages 2>/dev/null)" || missing=$?
  if [[ $missing -eq 3 && -n "$need" ]]; then
    echo; echo "AIKB needs a few system packages to show its window. This command installs them:"; echo "  $need"
    answer=n; if [[ -t 0 && -t 1 ]]; then read -r -p "Run it now? It may ask for your password. [Y/n] " answer || answer=n; fi
    if [[ -z "$answer" || "$answer" == [Yy]* ]]; then
      $need || true
      "$BIN/aikb" --missing-packages >/dev/null 2>&1 && missing=0
    fi
    [[ $missing -eq 0 ]] || { echo "AIKB is installed, but it can't open until those packages are there."; exit $rc; }
  elif [[ $missing -eq 3 ]]; then
    echo "AIKB is installed, but it needs WebKitGTK 4.1 and GTK 3. Install them with your package manager."; exit $rc
  fi
  echo "AIKB is installed. Open it from your app menu, or run: ${BIN/#$HOME/\~}/aikb"
fi
exit $rc
