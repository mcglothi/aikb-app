#!/bin/bash
# Run the older suites in core-tests against the app's m1 to m4 packages.
# Builds a throwaway "work root" whose src/ folders are links to aikb_app's subpackages.
set -uo pipefail
APP="$(cd "$(dirname "$0")" && pwd)"; WORK="$(cd "$APP/../core-tests" && pwd)"
SHIM="$(mktemp -d "${TMPDIR:-/tmp}/aikb-rc-shim.XXXXXX")"
for m in m1 m2 m4; do mkdir -p "$SHIM/$m/tests"; ln -s "$APP/aikb_app/$m" "$SHIM/$m/src"; done
mkdir -p "$SHIM/m3/tests"; ln -s "$APP/aikb_app/m3" "$SHIM/m3/m3_sync"; ln -s "$APP/aikb_app/m1" "$SHIM/m3/src"
mkdir -p "$SHIM/m4/audit" "$SHIM/m4/trial-matrix" "$SHIM/aikb-2.0-preview"
ln -s "$APP/aikb_app" "$SHIM/aikb-2.0-preview/aikb_preview"
# fixtures/UI the tests read, and an importable aikb_app next to each src/ for the tests' own subprocesses
for m in m1 m2 m3 m4; do ln -s "$APP/aikb_app" "$SHIM/$m/aikb_app"; for extra in fixtures ui; do [ -e "$WORK/$m/$extra" ] && ln -s "$WORK/$m/$extra" "$SHIM/$m/$extra"; done; done
cp "$WORK"/m1/tests/test_m1_all.py "$WORK"/m1/tests/test_m1_mcp_adapter.py "$SHIM/m1/tests/"
cp "$WORK"/m2/tests/test_m2_all.py "$SHIM/m2/tests/"
cp "$WORK"/m3/tests/test_m3_all.py "$WORK"/m3/tests/test_m3_http_transport.py "$SHIM/m3/tests/"
cp "$WORK"/m4/tests/test_m4_all.py "$SHIM/m4/tests/"
cp "$WORK"/m4/audit/test_m4_redteam_audit.py "$SHIM/m4/audit/"
cp "$WORK"/m4/trial-matrix/test_trial_edge_cases.py "$SHIM/m4/trial-matrix/"
# RC1 explicitly gates publication of an upgrade marker to a legacy remote.
# Exercise both the new refusal and the original offline-client scenario with consent.
python3 - "$SHIM/m4/trial-matrix/test_trial_edge_cases.py" <<'PY'
from pathlib import Path
import sys
p = Path(sys.argv[1]); text = p.read_text()
old = '''        s_a = m3_sync.sync_workspace_with_remote(
            ws_a, branch="main", visibility_resolver=lambda _: "private", client_format=2
        )
        self.assertEqual(s_a["status"], "pushed")'''
new = '''        blocked = m3_sync.sync_workspace_with_remote(
            ws_a, branch="main", visibility_resolver=lambda _: "private", client_format=2
        )
        self.assertEqual(blocked["status"], "readonly_unverified_remote")
        s_a = m3_sync.sync_workspace_with_remote(
            ws_a, branch="main", visibility_resolver=lambda _: "private", client_format=2,
            allow_migration_publish=True
        )
        self.assertEqual(s_a["status"], "pushed")'''
assert text.count(old) == 1, "mixed-version trial anchor changed"
p.write_text(text.replace(old, new))
PY
if [ "$?" != 0 ]; then exit 1; fi
export PYTHONPATH="$APP" AIKB_WORK_ROOT="$SHIM"
PY="${PY:-python3}"
rc=0
for t in m1/tests/test_m1_all.py m1/tests/test_m1_mcp_adapter.py m2/tests/test_m2_all.py m3/tests/test_m3_all.py m3/tests/test_m3_http_transport.py m4/tests/test_m4_all.py m4/audit/test_m4_redteam_audit.py m4/trial-matrix/test_trial_edge_cases.py; do
  d="$SHIM/$(dirname "$(dirname "$t")")"
  if out=$(cd "$d" && "$PY" -m pytest -q -p no:cacheprovider "$SHIM/$t" 2>&1); then
    echo "$t :: $(printf '%s\n' "$out" | tail -2 | tr '\n' ' ')"
  else
    echo "$t :: FAILED"
    printf '%s\n' "$out" | tail -30
    rc=1
  fi
done
[ -n "${KEEP_SHIM:-}" ] && echo "shim kept: $SHIM" || rm -rf "$SHIM"
exit $rc
