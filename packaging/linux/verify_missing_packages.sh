#!/usr/bin/env bash
# Runs INSIDE a test guest: with the window's system packages gone, install.sh offers to add them and the app says what is wrong.
# usage: verify_missing_packages.sh TARBALL
set -uo pipefail; T=$(realpath "$1"); export HOME="$(mktemp -d /tmp/aikb-pk-home.XXXX)"; cd "$HOME"; pass=0; fail=0
ok(){ echo "PASS $1"; pass=$((pass+1)); }; bad(){ echo "FAIL $1 :: ${2:-}"; fail=$((fail+1)); }
# run a command in a terminal of its own and type one answer
typed(){ python3 - "$@" <<'PY'
import os, pty, sys
pid, fd = pty.fork()
if pid == 0: os.execvp(sys.argv[2], sys.argv[2:])
seen = b""; sent = False
while True:
    try: part = os.read(fd, 4096)
    except OSError: break
    if not part: break
    seen += part
    if not sent and b"[Y/n]" in seen: os.write(fd, sys.argv[1].encode() + b"\n"); sent = True
print(seen.decode(errors="replace")); os.waitpid(pid, 0)
PY
}
GUI="xvfb-run -a"; command -v dbus-run-session >/dev/null && GUI="dbus-run-session -- xvfb-run -a"
if command -v dnf >/dev/null; then sudo rpm -e --nodeps webkit2gtk4.1 >/dev/null 2>&1; want="sudo dnf install"; else sudo dpkg --force-depends -r gir1.2-webkit2-4.1 >/dev/null 2>&1; want="sudo apt-get install"; fi
tar -xzf "$T" 2>/dev/null || { rm -rf AIKB; python3 -m tarfile -e "$T" .; }
out=$(AIKB/install.sh </dev/null 2>&1); rc=$?
if [[ $rc -eq 0 ]] && grep -q "$want" <<<"$out" && grep -q "can't open until" <<<"$out"; then ok "without a terminal it only shows the command"; else bad "without a terminal" "rc=$rc $(tail -4 <<<"$out")"; fi
mkdir bin; printf '#!/bin/sh\nprintf "%%s\\n" "$@" > %s/told\n' "$HOME" > bin/kdialog; chmod +x bin/kdialog; mkdir ws; echo "- n" > ws/n.md
PATH="$HOME/bin:$PATH" $GUI timeout 60 .local/bin/aikb --workspace "$HOME/ws" >gui.out 2>&1; rc=$?
if [[ $rc -eq 3 ]] && grep -q "$want" told; then ok "opened from the menu, a message says why"; else bad "message on screen" "rc=$rc $(tail -3 gui.out) $(cat told 2>&1 | tail -2)"; fi
typed n AIKB/install.sh > no.out 2>&1
if grep -q "Run it now" no.out && grep -q "can't open until" no.out && ! .local/bin/aikb --missing-packages >/dev/null; then ok "answering no installs nothing"; else bad "answering no" "$(tail -4 no.out)"; fi
typed "" AIKB/install.sh > yes.out 2>&1
if .local/bin/aikb --missing-packages >/dev/null && grep -q "Open it from your app menu" yes.out; then ok "pressing Enter installs them"; else bad "pressing Enter" "$(tail -6 yes.out)"; fi
r=$($GUI .local/bin/aikb --workspace "$HOME/ws" --measure-ready 2>&1 | tail -1); if grep -q first_interactive_ms <<<"$r"; then ok "the window opens $r"; else bad "the window opens" "$r"; fi
AIKB/install.sh uninstall >/dev/null 2>&1; [[ ! -e .local/bin/aikb && -e ws/n.md ]] && ok "uninstalled, notes kept" || bad uninstall
echo "SUMMARY pass=$pass fail=$fail"; rm -rf "$HOME"; exit $((fail > 0))
