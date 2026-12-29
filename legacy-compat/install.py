#!/usr/bin/env python3
"""Add the AIKB 1.x write guard to a 1.x tooling checkout.

Inserts small marked blocks; never replaces a file, so local edits survive.
Default is a dry run.

  python3 -B install.py --root ~/code/AIKB            # show the plan
  python3 -B install.py --root ~/code/AIKB --apply
  python3 -B install.py --root ~/code/AIKB --verify   # exit 0 only if fully guarded
  python3 -B install.py --root ~/code/AIKB --remove
"""
from __future__ import annotations

import argparse
import ast
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

BEGIN = "# >>> aikb-legacy-guard >>>"
END = "# <<< aikb-legacy-guard <<<"
BLOCK_RE = re.compile(rf"^[ \t]*{re.escape(BEGIN)}\r?\n.*?^[ \t]*{re.escape(END)}\r?\n",
                      re.M | re.S)
GUARD_REL = "_tools/legacy-guard/aikb_legacy_guard.py"
MP = "_tools/memory-pipeline/"
SERVER = "_tools/aikb-search/server.py"
RUNTIME = MP + "runtime_cli.py"

# Write-only scripts: refused outright when the workspace is read-only.
SCRIPTS = [MP + name + ".py" for name in (
    "approvals_cli", "auto_merge", "auto_triage", "autonomous_reorg", "build_candidates",
    "build_temporal_graph", "compact_events", "conflict_scan", "doctor", "dream_cycle",
    "export_memory", "hopper_nightly", "ingest_runtime", "nightly_maintenance",
    "promotion_gate", "proposals_cli", "propose_patches", "queue_reorg_suggestions",
    "resolve_conflicts", "retention_check", "review_candidates", "scratchpad",
    "telegram_ideas_bot", "write_gateway")] + [
    "_tools/idea-shortlist/shortlist.py", "_tools/aikb-links/indexer.py",
    "_tools/drift-check.py", "_tools/health-check.py"]
# No __main__ block: guard goes after the last top-level import.
MODULES = ["_tools/runtime/log_playbook_load.py"]
SERVER_TOOLS = ["aikb_remember", "aikb_forget", "aikb_feedback", "aikb_handoff_send",
                "aikb_session_claim", "aikb_session_release", "aikb_session_closeout"]
# Messages between agents, claims and handoffs: these go on after an upgrade to 2.0.
SHARED_TOOLS = {"aikb_handoff_send", "aikb_session_claim", "aikb_session_release",
                "aikb_session_closeout"}
SHARED_HOOKS = {MP + "aikb-session-stop.sh", MP + "hermes-session-stop.sh"}
# path: (anchor regex, "before"|"after", root variable, exit code when refused)
SHELL = {
    MP + "aikb-session-stop.sh": (r"^PY=", "before", "ROOT", 0),
    MP + "hermes-session-stop.sh": (r"^PY=", "before", "ROOT", 0),
    MP + "shutdown_finalize.sh": (r"^PY_BIN=", "before", "ROOT", 0),
    MP + "aikb-nightly-backup.sh": (r"^HOST=", "before", "ROOT", 3),
    "sync.sh": (r"^SCRIPT_DIR=", "after", "SCRIPT_DIR", 3),
}


class Unsupported(Exception):
    pass


def up(rel: str) -> int:
    return rel.count("/")


def block(indent: str, lines: list[str], newline: str) -> str:
    return "".join(f"{indent}{line}{newline}" for line in [BEGIN, *lines, END])


def py_import(rel: str) -> list[str]:
    return ["import sys as _g_sys",
            "from pathlib import Path as _g_Path",
            f"_g_root = _g_Path(__file__).resolve().parents[{up(rel)}]",
            "_g_sys.path.insert(0, str(_g_root / '_tools' / 'legacy-guard'))",
            "import aikb_legacy_guard as _aikb_guard"]


def body_start(node) -> ast.stmt:
    body = node.body
    first = body[0]
    if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)):
        if len(body) == 1:
            raise Unsupported("function has no body after its docstring")
        first = body[1]
    return first


def insert_points(rel: str, text: str, newline: str) -> list[tuple[int, str]]:
    """(0-based line index, block) pairs for one Python file."""
    tree = ast.parse(text)
    lines = text.splitlines(keepends=True)

    def at(stmt, extra):
        line = lines[stmt.lineno - 1]
        indent = line[: len(line) - len(line.lstrip())]
        if line.encode()[: stmt.col_offset].strip():
            raise Unsupported(f"statement shares its line at {stmt.lineno}")
        return stmt.lineno - 1, block(indent, py_import(rel) + extra, newline)

    functions = {n.name: n for n in tree.body
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    if rel == SERVER:
        points = []
        for name in SERVER_TOOLS + ["_log_telemetry"]:
            if name not in functions:
                # An older server simply lacks that tool.
                continue
            answer = "return None" if name == "_log_telemetry" else "return _g_message"
            need = "shared" if name in SHARED_TOOLS else "write"
            points.append(at(body_start(functions[name]), [
                f"_g_message = _aikb_guard.refusal(AIKB_ROOT, need={need!r})",
                "if _g_message:", f"    {answer}"]))
        unknown = sorted({name for name in functions if name.startswith("aikb_")} - set(SERVER_TOOLS)
                         - {"aikb_search", "aikb_startup_context", "aikb_request_compaction"})
        if unknown:
            raise Unsupported(f"unrecognised MCP tools: {', '.join(unknown)}")
        read = ["_g_message = _aikb_guard.refusal(AIKB_ROOT, need='read')",
                "if _g_message:", "    return _g_message"]
        if "aikb_startup_context" in functions:
            points.append(at(body_start(functions["aikb_startup_context"]), read))
        if "aikb_search" not in functions:
            raise Unsupported("search path not recognised; cannot enforce the connector boundary")
        points.append(at(body_start(functions["aikb_search"]), read))
        return points
    if rel == RUNTIME:
        if "main" not in functions:
            raise Unsupported("no main()")
        return [at(body_start(functions["main"]), [
            "_g_code = _aikb_guard.runtime_cli_gate(globals(), parse_args())",
            "if _g_code is not None:", "    return _g_code"])]
    enforce = ["_aikb_guard.enforce(globals().get('AIKB_ROOT'), globals().get('ROOT'), _g_root)"]
    if rel in MODULES:
        imports = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
        if not imports:
            raise Unsupported("no imports to anchor on")
        return [(imports[-1].end_lineno, block("", py_import(rel) + enforce, newline))]
    for node in tree.body:
        test = getattr(node, "test", None)
        if (isinstance(node, ast.If) and isinstance(test, ast.Compare)
                and getattr(test.left, "id", "") == "__name__"):
            return [at(node.body[0], enforce)]
    raise Unsupported("no __main__ block")


def shell_points(rel: str, text: str, newline: str) -> list[tuple[int, str]]:
    anchor, where, variable, code = SHELL[rel]
    lines = text.splitlines(keepends=True)
    index = next((i for i, line in enumerate(lines) if re.match(anchor, line)), None)
    if index is None:
        raise Unsupported(f"anchor {anchor} not found")
    guard = "../" * up(rel) + GUARD_REL
    shared = rel in SHARED_HOOKS
    body = [
        f'AIKB_GUARD="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)/{guard}"',
        f'AIKB_GUARD_ROOT="${variable}"',
        'AIKB_GUARD_PY="${PY_BIN:-$(command -v python3)}"',
        '"$AIKB_GUARD_PY" -B "$AIKB_GUARD" check "$AIKB_GUARD_ROOT"'
        f'{" shared" if shared else ""} </dev/null || {{',
        f'  echo "[aikb-guard] {Path(rel).name}: skipped, nothing written" >&2; exit {code}; }}',
        "export AIKB_GUARD AIKB_GUARD_ROOT AIKB_GUARD_PY" + (" AIKB_GUARD_SHARED=1" if shared else ""),
        'git() { "$AIKB_GUARD_PY" -B "$AIKB_GUARD" git-check "$AIKB_GUARD_ROOT" "$@" </dev/null '
        '|| return 3; command git "$@"; }',
        "export -f git",
    ]
    return [(index + (where == "after"), block("", body, newline))]


def guarded(rel: str, original: str) -> str:
    newline = "\r\n" if "\r\n" in original else "\n"
    points = (shell_points if rel in SHELL else insert_points)(rel, original, newline)
    lines = original.splitlines(keepends=True)
    for index, text in sorted(points, reverse=True):
        lines.insert(index, text)
    result = "".join(lines)
    check_syntax(rel, result)
    return result


def check_syntax(rel: str, text: str) -> None:
    if rel.endswith(".py"):
        compile(text, rel, "exec")
        return
    if os.name == "nt":
        return  # "bash" there may be WSL's; the blocks are the same ones that are checked elsewhere
    done = subprocess.run(["bash", "-n"], input=text.encode(), capture_output=True)
    if done.returncode:
        raise Unsupported("bash -n rejects the patched script")


def read(path: Path) -> str:
    with path.open(encoding="utf-8", newline="") as handle:
        return handle.read()


def replace_file(path: Path, text: str, mode: int) -> None:
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".aikb-guard-")
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)
    os.chmod(temporary, mode)
    os.replace(temporary, path)


def plan(root: Path, remove: bool):
    """Compute every change before writing any. Returns (changes, problems)."""
    changes, problems = [], []
    for rel in [RUNTIME, SERVER, *SCRIPTS, *MODULES, *SHELL]:
        path = root / rel
        if not path.is_file():
            continue
        if path.is_symlink():
            problems.append(f"{rel}: is a symlink; guard its target by hand")
            continue
        try:
            current = read(path)
            original = BLOCK_RE.sub("", current)
            if BEGIN in original:
                raise Unsupported("damaged guard block; fix by hand")
            wanted = original if remove else guarded(rel, original)
        except (Unsupported, SyntaxError, UnicodeError) as exc:
            problems.append(f"{rel}: {exc}")
            continue
        if wanted != current:
            changes.append((rel, wanted))
    return changes, problems


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", required=True, type=Path, help="1.x AIKB checkout")
    action = parser.add_mutually_exclusive_group()
    for flag in ("--apply", "--remove", "--verify"):
        action.add_argument(flag, action="store_true")
    args = parser.parse_args(argv)
    root = args.root.expanduser().resolve()
    if not (root / RUNTIME).is_file():
        print(f"Not a 1.x AIKB checkout (missing {RUNTIME}): {root}", file=sys.stderr)
        return 2
    source = read(Path(__file__).resolve().parent / "aikb_legacy_guard.py")
    target = root / GUARD_REL
    changes, problems = plan(root, args.remove)
    for problem in problems:
        print(f"UNSUPPORTED {problem}", file=sys.stderr)
    stale_guard = not args.remove and (not target.is_file() or read(target) != source)

    if args.verify:
        for rel, _ in changes:
            print(f"UNGUARDED {rel}")
        if stale_guard:
            print(f"UNGUARDED {GUARD_REL} missing or out of date")
        ok = not (changes or problems or stale_guard)
        print("verified: every known entry point is guarded" if ok else "NOT fully guarded")
        return 0 if ok else 1
    if problems and not args.remove:
        print("Nothing changed. Resolve the entries above; do not enable 2.0 sync.", file=sys.stderr)
        return 1
    verb = "remove from" if args.remove else "guard"
    for rel, _ in changes:
        print(f"{verb} {rel}")
    if not (args.apply or args.remove):
        print(f"Dry run: {len(changes)} file(s) would change. Re-run with --apply.")
        return 0
    if args.apply:
        target.parent.mkdir(parents=True, exist_ok=True)
        replace_file(target, source, 0o644)  # guard first, so blocks never point at nothing
    for rel, text in changes:
        replace_file(root / rel, text, (root / rel).stat().st_mode & 0o7777)
    if args.remove and target.is_file() and not problems:
        target.unlink()
        if not any(target.parent.iterdir()):
            target.parent.rmdir()
    print(f"done: {len(changes)} file(s) changed")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
