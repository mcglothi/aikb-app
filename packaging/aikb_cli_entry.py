"""Console twin of AIKB.exe on Windows: `aikb-cli mcp --assistant ID`, `aikb-cli list`, `aikb-cli --version`."""
import sys

from aikb_app.main import main

args = sys.argv[1:]
raise SystemExit(main(args if args[:1] in (["mcp"], ["cli"], ["--version"], ["--check-connection"], ["--semantic-worker"]) else ["cli", *args]))
