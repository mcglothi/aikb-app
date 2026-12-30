"""The packaged assistant CLI and window launcher."""
import argparse
import json
import sys
from pathlib import Path

from aikb_app.backend import Aikb2PreviewBackend
from aikb_app.m1.mcp_adapter import AikbM1McpAdapter
from aikb_app.platform_dirs import MissingWorkspace, fill_default_dirs, require_workspace


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="AIKB command line", allow_abbrev=False)
    parser.add_argument("--workspace")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for command in ("propose", "list", "search", "mcp"):
        p = sub.add_parser(command, allow_abbrev=False)
        p.add_argument("--assistant", required=True)
        if command != "mcp":
            p.add_argument("--domain", default="personal" if command == "propose" else "")
            p.add_argument("--project", default="")
        if command == "propose":
            p.add_argument("--value", required=True)
            p.add_argument("--predicate", default="assistant.preference")
        if command == "search":
            p.add_argument("--query", required=True)
    sync = sub.add_parser("sync", allow_abbrev=False)
    sync.add_argument("--remote", default="origin")
    sync.add_argument("--push", action="store_true")
    sync.add_argument("--legacy-clients-ready", action="store_true")
    desktop = sub.add_parser("desktop", allow_abbrev=False)
    desktop.add_argument("--measure-ready", action="store_true")
    desktop.add_argument("--theme", choices=("dark", "light", "high-contrast-dark", "high-contrast-light"))
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    fill_default_dirs(args)
    try:
        require_workspace(Path(args.workspace).expanduser())
    except MissingWorkspace as exc:
        print(exc, file=sys.stderr)
        return 2
    if args.cmd == "mcp":
        from aikb_app.m1.mcp_adapter import main as mcp_main
        return mcp_main(["--workspace", args.workspace, "--staging", args.staging, "--assistant", args.assistant])
    if args.cmd in ("propose", "list", "search"):
        try:
            adapter = AikbM1McpAdapter(Path(args.workspace), Path(args.staging), args.assistant)
        except MissingWorkspace as exc:
            print(exc, file=sys.stderr)
            return 2
        except ValueError:
            print("Not accepted: invalid assistant or workspace")
            return 1
        if args.cmd == "propose":
            message, error = adapter.aikb_remember(args.value, domain=args.domain, project=args.project,
                                                  predicate=args.predicate)
            print(message)
            return 1 if error else 0
        result = adapter.service.assistant_retrieve(adapter.bound_assistant, getattr(args, "query", ""),
                                                    domain=args.domain or None, project=args.project or None)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("status") == "ok" else 4
    try:
        backend = Aikb2PreviewBackend(Path(args.workspace), Path(args.staging), Path(args.state), create=False)
    except MissingWorkspace as exc:
        print(exc, file=sys.stderr)
        return 2
    if args.cmd == "desktop":
        from aikb_app.app import launch_desktop
        if args.theme:
            backend.set_preferences(theme=args.theme)
        return launch_desktop(backend, measure_ready=args.measure_ready)
    result = backend.sync_committed(args.remote, args.push, args.legacy_clients_ready)
    print(json.dumps(result, indent=2))
    return 0 if result.get("status") in {"synced", "up_to_date", "pulled_ff", "pushed", "ready_to_push", "merged_clean"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
