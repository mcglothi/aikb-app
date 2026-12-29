"""python -m aikb_wsl_import {distros|find|preflight SRC DEST|import SRC DEST}  (JSON on stdout)

Exit codes: 0 ok, 1 refused or blocked, 2 bad usage.
"""
import argparse
import sys

from . import core


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="aikb_wsl_import", description="Copy an AIKB out of WSL, safely.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("distros")
    sub.add_parser("find")
    for name in ("preflight", "import"):
        p = sub.add_parser(name)
        p.add_argument("source")
        p.add_argument("destination")
        if name == "import":
            p.add_argument("--require-git", action="store_true")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "distros":
            out = {"status": "ok", "distros": core.list_distros()}
        elif args.cmd == "find":
            out = {"status": "ok", **core.find_candidates()}
        elif args.cmd == "preflight":
            out = core.preflight(args.source, args.destination)
        else:
            out = core.run_import(args.source, args.destination, require_git=args.require_git)
    except core.ImportRefused as exc:
        out = exc.as_dict()
    except (OSError, core.subprocess.TimeoutExpired) as exc:
        out = {"status": "error", "code": "io_error", "message": type(exc).__name__, "details": {}}
    print(core.manifest_json(out))
    return 0 if out["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
