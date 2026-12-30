"""Show the last problem report in Finder, Explorer or the file manager, so the person can look at it and attach it."""
import os
from pathlib import Path
import subprocess
import sys
import tarfile


def reveal(file, *, folder=False):
    if os.name == "nt":  # Explorer wants this exact spelling, with the quotes after the comma
        subprocess.Popen(["explorer", str(file)] if folder else f'explorer /select,"{file}"')
    else:
        args = ["/usr/bin/open", str(file)] if folder else ["/usr/bin/open", "-R", str(file)]
        subprocess.Popen(args if sys.platform == "darwin" else ["xdg-open", str(file if folder else Path(file).parent)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class ReportOwner:
    """For the window only. The page cannot name a file."""

    def support_show(self):
        made = []
        try:
            made = sorted((p for p in self.exports_dir.glob("aikb-support-bundle*.tar.gz") if p.is_file()), key=lambda p: p.stat().st_mtime)
            safe = made and self.m4_support.verify_support_bundle(made[-1]).get("safe_to_share")
        except (OSError, ValueError, tarfile.TarError, EOFError):
            safe = False
        if not made:
            return dict(status="error", message="There is no report yet. Make one first.")
        if not safe:  # never hand over a report that failed the privacy check
            return dict(status="error", message="The last report did not pass the privacy check, so do not share it. Make a new one.")
        try:
            reveal(made[-1])
        except OSError:
            return dict(status="error", message=f"AIKB could not open the folder. The report is here: {made[-1]}")
        return dict(status="ok", name=made[-1].name)
