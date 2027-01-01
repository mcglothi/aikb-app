#!/usr/bin/env bash
# Real desktops always have a D-Bus session bus; give the headless run one too when available.
GUI="xvfb-run -a"; command -v dbus-run-session >/dev/null && GUI="dbus-run-session -- xvfb-run -a"
# Runs INSIDE a test guest with a throwaway HOME. usage: verify_in_guest.sh <tarball>
set -uo pipefail
T="$1"; export HOME="$(mktemp -d /tmp/aikb-rc-home.XXXX)"; cd "$HOME"
pass=0; fail=0; ok(){ echo "PASS $1"; pass=$((pass+1)); }; bad(){ echo "FAIL $1 :: ${2:-}"; fail=$((fail+1)); }
if tar -xzf "$T" 2>/dev/null; then ok extract; else rm -rf AIKB; python3 -m tarfile -e "$T" . && ok "extract (python tarfile; GNU tar failed, known emulator issue)" || bad extract; fi
out=$(AIKB/install.sh 2>&1); rc=$?
[[ $rc -eq 0 ]] && ok "install rc=0" || bad install "$out"
[[ -x .local/bin/aikb ]] && ok launcher || bad launcher
grep -q '^Name=AIKB$' .local/share/applications/aikb.desktop && ok desktop-entry || bad desktop-entry
v=$(.local/bin/aikb --version 2>&1); echo "$v" | grep -q '"2.0.0-rc.9"' && ok "version $v" || bad version "$v"
m=$(.local/bin/aikb mcp --assistant claude-code 2>&1); echo "$m" | grep -q "No AIKB workspace is set up yet" && ok "mcp explains missing workspace" || bad mcp-noworkspace "$m"
mkdir -p "My AIKB"; echo "- keep me" > "My AIKB/notes.md"
r=$($GUI .local/bin/aikb --workspace "$HOME/My AIKB" --measure-ready 2>&1 | tail -1)
echo "$r" | grep -q first_interactive_ms && ok "gui ready $r" || bad gui "$r"
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}' '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  | .local/bin/aikb mcp --assistant claude-code --workspace "$HOME/My AIKB" > mcp.out 2>mcp.err
grep -q aikb_search mcp.out && ok "mcp stdio tools/list" || bad mcp "$(head -c 300 mcp.err)"
c=$(.local/bin/aikb cli --workspace "$HOME/My AIKB" list --assistant claude-code 2>&1); grep -q '"status": "denied"' <<<"$c" && ok "cli: no access until it is given" || bad cli "$(echo "$c" | head -3)"
rm -f .local/share/aikb-app/current/AIKB
out=$(AIKB/install.sh repair 2>&1); [[ $? -eq 0 && -x .local/share/aikb-app/current/AIKB ]] && ok "repair restores deleted exe" || bad repair "$out"
out=$(AIKB/install.sh 2>&1); [[ $? -eq 0 ]] && ok "rerun install.sh on same version" || bad rerun "$out"
# no git on PATH: opening a git-backed 1.x folder must not crash or hang
mkdir -p nogit/bin nogit/ws; for t in python3 sh bash env; do ln -sf "$(command -v $t)" nogit/bin/; done
mkdir -p nogit/ws/.git; echo "# i" > nogit/ws/_index.md && echo "s: 1" > nogit/ws/_state.yaml
out=$($GUI env PATH="$PWD/nogit/bin" .local/bin/aikb --workspace nogit/ws --measure-ready 2>&1); r=$?
[[ $r -eq 0 ]] && grep -q first_interactive_ms <<<"$out" && [[ ! -e nogit/ws/.aikb ]] && ok "no git installed: 1.x folder opens, nothing written" || bad "no-git" "rc=$r $(echo "$out" | tail -3)"
# next beta: same files, manifest says rc.10; ./install.sh must pick "update" on its own
cp -a AIKB AIKB-next && python3 - <<'PY'
import json; p="AIKB-next/aikb-manifest.json"; m=json.load(open(p)); m["app_version"]="2.0.0-rc.10"; open(p,"w").write(json.dumps(m, indent=2)+"\n")
PY
out=$(AIKB-next/install.sh 2>&1); st=$(AIKB/install.sh status 2>&1)
[[ $? -eq 0 ]] && grep -q '"action": "update"' <<<"$out" && grep -q '2.0.0-rc.10' <<<"$st" && ok "install.sh updates rc.9 -> rc.10 by itself" || bad "update-next" "$(echo "$out" | head -5)"
.local/bin/aikb --version >/dev/null 2>&1 && ok "app runs after update" || bad "post-update run"
out=$(AIKB/install.sh uninstall 2>&1); [[ $? -eq 0 && ! -e .local/bin/aikb ]] && ok uninstall || bad uninstall "$out"
[[ "$(cat "My AIKB/notes.md")" == "- keep me" ]] && ok "workspace untouched by uninstall" || bad workspace
echo "SUMMARY pass=$pass fail=$fail"
rm -rf "$HOME"
