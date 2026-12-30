"""A brand-new AIKB: the current storage, in a Git repository from the first minute, so that it can be connected later."""
import subprocess
from pathlib import Path

from aikb_app import device_grants, filelock, first_steps, legacy_markdown, memory_store, record_sync, upgrade_owner

WORDS = {
    "other_files": "This folder holds other files. Choose an empty folder for a new AIKB, or the folder of an AIKB you already have.",
    "nested": "This folder is inside another Git repository. Choose a folder somewhere else for your AIKB.",
    "failed": "AIKB could not set up this folder. Check that you may write to it, then try again.",
}


def _entries(folder):
    return [p for p in Path(folder).iterdir() if p.name not in (".DS_Store", "desktop.ini", "Thumbs.db")]


def is_empty(folder):
    """Nothing here but, at most, a Git repository without a commit: an earlier try that was cut short."""
    names = _entries(folder)
    if any(p.name != ".git" for p in names):
        return False
    return not names or not record_sync._Repo(Path(folder)).head()


def is_aikb(folder):
    return ((Path(folder) / ".aikb/workspace.json").is_file() or memory_store.is_format3(folder) or upgrade_owner.starts_with_upgrade(folder))


def can_reopen(folder):
    """Recovery only opens recognized workspaces. It never tries to initialize one."""
    marker = folder / ".aikb" / "workspace.json"
    try:
        meta = first_steps._read(marker)
        if marker.exists() and not meta:
            return False
        if meta.get("format_version") == 3:
            return bool(memory_store._workspace_id(folder))
        if meta.get("format_version") == 2:
            return bool(meta.get("workspace_id")) and isinstance(meta["workspace_id"], str)
        return legacy_markdown.requires_upgrade(folder, meta)
    except (OSError, ValueError):
        return False


def start_git(folder):
    """Put this AIKB in a Git repository of its own. The person's other files are left for them to add."""
    if not (folder / ".git").exists():
        if any((parent / ".git").exists() for parent in folder.parents):
            raise OSError("inside another repository")
        done = subprocess.run([filelock.git_executable(), "init", "-q", "-b", "main"], cwd=folder, capture_output=True,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if done.returncode:
            raise OSError("git init failed")
    device_grants.ensure_local_exclusion(folder)
    record_sync._recall(folder)
    store = memory_store._store(folder)
    with memory_store._app_lock(store.local, wait=True):
        record_sync._commit(record_sync._Repo(folder), store)


def create(folder):
    folder = Path(folder).resolve()
    if any((parent / ".git").exists() for parent in folder.parents):
        raise OSError("inside another repository")
    memory_store.create_workspace(folder)
    if filelock.git_executable():
        try:
            start_git(folder)
        except (OSError, record_sync.Stop):
            pass  # a signing rule or hook refused the first commit: the AIKB works, and Sync says what is wrong
    first_steps.begin(folder)


def prepare(folder):
    """A message when this folder cannot be used, else None. Sets up an empty folder."""
    try:
        if is_empty(folder) and any((parent / ".git").exists() for parent in Path(folder).resolve().parents):
            return WORDS["nested"]
        if is_empty(folder):
            create(folder)
        elif not is_aikb(folder):
            return WORDS["other_files"]
    except (OSError, ValueError, record_sync.Stop):
        return WORDS["failed"]
    return None
