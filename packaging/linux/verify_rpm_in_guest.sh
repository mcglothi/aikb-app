#!/usr/bin/env bash
# Runs INSIDE a Fedora test guest: the package brings what the window needs, the app is the tested one, and removing it keeps the notes.
# usage: verify_rpm_in_guest.sh FILE.rpm FILE.tar.gz
R=$(realpath "$1"); T=$(realpath "$2"); export HOME="$(mktemp -d /tmp/aikb-rpm-home.XXXX)"; cd "$HOME"; pass=0; fail=0
ok(){ echo "PASS $1"; pass=$((pass+1)); }
bad(){ echo "FAIL $1 :: ${2:-}"; fail=$((fail+1)); }
is(){ local n=$1 o; shift; if o=$("$@" 2>&1); then ok "$n"; else bad "$n" "$(tail -4 <<<"$o")"; fi; }
X="xvfb-run -a"; command -v dbus-run-session >/dev/null && X="dbus-run-session -- $X"

sudo dnf remove -y aikb >/dev/null 2>&1; sudo rpm -e --nodeps webkit2gtk4.1 >/dev/null 2>&1
if rpm -q webkit2gtk4.1 >/dev/null; then bad "webkit is gone before the test"; else ok "webkit is gone before the test"; fi
is "dnf installs the package" sudo dnf install -y "$R"
is "Fedora added webkit by itself" rpm -q webkit2gtk4.1
is "all files as packaged" rpm -V aikb
tar -xzf "$T" 2>/dev/null || { rm -rf AIKB; python3 -m tarfile -e "$T" .; }  # GNU tar fails in the emulated guest
is "the app is the one from the download" bash -c 'diff -r AIKB/_internal /opt/aikb/_internal && cmp AIKB/AIKB /opt/aikb/AIKB'
if grep -q '^Exec=/usr/bin/aikb$' /usr/share/applications/aikb.desktop && [[ -f /usr/share/icons/hicolor/256x256/apps/aikb.png ]]; then ok "app menu entry and icon"; else bad "app menu entry and icon"; fi
v=$(aikb --version 2>&1); if grep -q '"2.0.0-rc.8"' <<<"$v"; then ok "version"; else bad version "$v"; fi

mkdir "My AIKB"; echo "- keep me" > "My AIKB/notes.md"
r=$($X aikb --workspace "$HOME/My AIKB" --measure-ready 2>&1 | tail -1)
if grep -q first_interactive_ms <<<"$r"; then ok "the window opens $r"; else bad "the window opens" "$r"; fi
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}' '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  | /opt/aikb/AIKB mcp --assistant claude-code --workspace "$HOME/My AIKB" > mcp.out 2>&1
if grep -q aikb_search mcp.out; then ok "an assistant can connect"; else bad "an assistant can connect" "$(head -c 300 mcp.out)"; fi
mkdir old; git -C old init -q 2>/dev/null; echo "# i" > old/_index.md; echo "s: 1" > old/_state.yaml
r=$($X aikb --workspace "$HOME/old" --measure-ready 2>&1 | tail -1)
if grep -q first_interactive_ms <<<"$r" && [[ ! -e old/.aikb ]]; then ok "a 1.x folder opens, nothing written"; else bad "a 1.x folder opens" "$r"; fi

is "installing it again" sudo dnf reinstall -y "$R"
is "removing it" sudo dnf remove -y aikb
if [[ ! -e /opt/aikb && ! -e /usr/bin/aikb && "$(cat "My AIKB/notes.md")" == "- keep me" ]]; then ok "nothing left behind, notes kept"; else bad "nothing left behind" "$(ls -d /opt/aikb /usr/bin/aikb 2>&1)"; fi
echo "SUMMARY pass=$pass fail=$fail"; rm -rf "$HOME"; exit $((fail > 0))
