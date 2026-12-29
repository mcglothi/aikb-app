#!/usr/bin/env bash
# Run inside an existing display session. Keep the harness off the app PATH.
# AIKB_DBUS_MODE=auto (default): in non-graphical sessions (e.g. Xvfb under
# systemd --user where /run/user/<uid>/bus has no DISPLAY), isolate D-Bus with
# dbus-run-session when available, or avoid a display-less systemd user bus so
# xdg-desktop-portal-gtk does not stall for 25s per backend.
set -eu
app=${1:?usage: measure_ready.sh APP [fresh|upgrade]}
case_name=${2:-fresh}
case "$case_name" in fresh|upgrade) ;; *) exit 2;; esac
limit=${AIKB_READY_SECONDS:-25}
[[ "$limit" =~ ^[1-9][0-9]?$ ]] || exit 2
dbus_mode=${AIKB_DBUS_MODE:-auto}
case "$dbus_mode" in auto|inherit|isolate) ;; *) exit 2;; esac

needs_dbus_isolation=0
if [[ "$dbus_mode" == "isolate" ]]; then
    needs_dbus_isolation=1
elif [[ "$dbus_mode" == "auto" ]]; then
    session_type=${XDG_SESSION_TYPE:-}
    # Graphical sessions (x11/wayland) normally import DISPLAY/WAYLAND_DISPLAY
    # into systemd --user. Headless/tty sessions with a user bus do not.
    if [[ "$session_type" != "wayland" && "$session_type" != "x11" ]]; then
        if [[ -n "${DBUS_SESSION_BUS_ADDRESS:-}" && "${DBUS_SESSION_BUS_ADDRESS}" == *"/run/user/"*"/bus"* ]] \
           || [[ -n "${XDG_RUNTIME_DIR:-}" && -S "${XDG_RUNTIME_DIR}/bus" ]]; then
            needs_dbus_isolation=1
        fi
    fi
fi

tmp_runtime=""
cleanup() {
    if [[ -n "$tmp_runtime" && -d "$tmp_runtime" ]]; then
        rm -rf "$tmp_runtime"
    fi
}
trap cleanup EXIT

cmd=(env "PATH=${AIKB_APP_PATH:-$PATH}" "$app" --case "$case_name" --measure-ready)
if [[ "$needs_dbus_isolation" == "1" ]]; then
    if command -v dbus-run-session >/dev/null 2>&1; then
        cmd=(dbus-run-session -- "${cmd[@]}")
    else
        tmp_runtime=$(mktemp -d "${TMPDIR:-/tmp}/aikb-xdg-runtime.XXXXXX")
        chmod 700 "$tmp_runtime"
        cmd=(env -u DBUS_SESSION_BUS_ADDRESS "XDG_RUNTIME_DIR=$tmp_runtime" "PATH=${AIKB_APP_PATH:-$PATH}" "$app" --case "$case_name" --measure-ready)
    fi
fi

# GNU timeout's default process group includes dbus-daemon and WebKit children.
# A blocked JS call can ignore a graceful close, so kill the whole group at the deadline.
if output=$(timeout -s KILL "${limit}s" "${cmd[@]}"); then
    line=${output##*$'\n'}
    if [[ "$line" =~ ^\{.*\"first_interactive_ms\"[[:space:]]*:[[:space:]]*[0-9]+(\.[0-9]+)?[[:space:]]*[,}].* ]]; then
        printf '%s\n' "$line"
        exit 0
    fi
    echo 'Missing readiness evidence' >&2
    exit 1
else
    rc=$?
    echo "Readiness failed (exit $rc, deadline ${limit}s)" >&2
    exit "$rc"
fi
