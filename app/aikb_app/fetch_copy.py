"""The first screen on a second computer: get the AIKB that is already in a private repository, without a terminal.

The copy is made beside the chosen folder and only takes its name when it is complete and really is an AIKB.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

from aikb_app import device_grants, filelock, github_setup, new_workspace, platform_dirs, record_sync, remote_privacy, sync_frontend
from aikb_app.github_setup import WORDS as GITHUB
from aikb_app.record_sync import MARKER, Stop

LOOK_AT = 60  # repositories, the last ones changed
WORDS = {
    "not_empty": "That folder already holds something. Choose an empty folder, or a new name.",
    "not_an_aikb": "That repository does not hold an AIKB.",
    "empty": "That repository is still empty. Sync the AIKB on your other computer first, or start a new one here.",
    "unsafe": "That repository holds a file that says what assistants may see. AIKB keeps that on each computer only, so it did not use this repository.",
    "no_git": "AIKB needs Git to get your AIKB.",
    "nested": new_workspace.WORDS["nested"],
    "failed": "AIKB could not get your AIKB. Nothing was changed on this computer. Check your connection and disk space, then try again.",
}


def _no(status, message=None):
    return {"status": status, "message": message or WORDS.get(status) or GITHUB[status]}


def _no_git():
    apple = sys.platform == "darwin"  # AIKB can open Apple's installer
    return dict(_no("no_git", WORDS["no_git"] + (" Apple provides it for free." if apple else " " + platform_dirs.git_setup()["guidance"])), install=apple)


def _holds(token, name):
    """"2", "1" or None: what the repository holds."""
    code, _ = github_setup._ask(f"/repos/{name}/contents/.aikb/workspace.json", token)
    if code == 200:
        return "2"
    code, _ = github_setup._ask(f"/repos/{name}/contents/_index.md", token) if code == 404 else (code, None)
    return "1" if code == 200 else None


def find(login=None):
    """The person's private repositories that hold an AIKB. Only names and one file in each are asked for."""
    if not filelock.git_executable():
        return _no_git()
    accounts, offline = github_setup._accounts(Path.home())
    if login:
        accounts = {login: accounts[login]} if login in accounts else {}
    if not accounts:
        return _no("offline" if offline else "sign_in")
    copies = {}
    for who, token in accounts.items():
        code, listed = github_setup._ask("/user/repos?visibility=private&affiliation=owner,collaborator,organization_member&sort=pushed&per_page=100", token)
        names = [one for one in listed if isinstance(one, dict) and one.get("full_name")][:LOOK_AT] if code == 200 and isinstance(listed, list) else []
        with ThreadPoolExecutor(8) as pool:
            for one, kind in zip(names, pool.map(lambda one: _holds(token, one["full_name"]), names)):
                if kind:
                    copies.setdefault(one["full_name"], {"name": one["full_name"], "url": f"https://github.com/{one['full_name']}.git", "login": who, "kind": kind})
    return {"status": "ok", "logins": list(accounts), "copies": list(copies.values())}


def _branch(repo):
    """The branch the server shows first, or None when there is nothing yet."""
    listed = repo.run("ls-remote", "--symref", "origin", "HEAD", timeout=120)
    if listed.returncode:
        raise Stop("unreachable")
    for line in listed.stdout.decode("utf-8", "replace").splitlines():
        if line.startswith("ref: refs/heads/"):
            return line[len("ref: refs/heads/"):].partition("\t")[0]
    heads = repo.run("ls-remote", "--heads", "origin", timeout=120).stdout.split()[1::2]
    names = [os.fsdecode(h).removeprefix("refs/heads/") for h in heads]
    return "main" if "main" in names else names[0] if names else None


def _move(source, target):
    for left in range(20, -1, -1):  # a virus scanner may still be looking at the new files
        try:
            return os.rename(source, target)
        except PermissionError:
            if not left:
                raise
            time.sleep(0.25)


def get(url, destination, login=None):
    """A complete copy in `destination`, or nothing at all."""
    url = url.strip() if isinstance(url, str) else ""
    if remote_privacy.where(url) is None or sync_frontend._embedded_credentials(url):
        return _no("not_an_address")
    git = filelock.git_executable()
    if not git:
        return _no_git()
    folder = Path(os.path.abspath(Path(destination).expanduser()))
    problem = platform_dirs.workspace_problem(folder)
    if problem:
        return _no("folder", problem)
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        return _no("not_empty")
    if any((parent / ".git").exists() for parent in folder.parents):
        return _no("nested")
    part = folder.with_name(f".aikb-part-{uuid.uuid4().hex[:12]}")
    made = [parent for parent in folder.parents if not parent.exists()]  # the innermost first
    try:
        folder.parent.mkdir(parents=True, exist_ok=True)
        done = subprocess.run([git, "init", "-q", "-b", "main", str(part)], capture_output=True, stdin=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if done.returncode:
            raise OSError("git init failed")
        repo = record_sync._Repo(part)
        if os.name == "nt":
            repo.out("config", "--local", "core.longpaths", "true")
        if login and url.lower().startswith("https://github.com/") and not github_setup._use_account(part, repo, login):
            return _no("other_account", GITHUB["other_account"].format(login=login))
        repo.out("remote", "add", "origin", url)
        branch = _branch(repo)
        if not branch:
            return _no("empty")
        if repo.run("fetch", "-q", "--no-tags", "origin", timeout=1800).returncode:
            raise Stop("unreachable")
        theirs = f"refs/remotes/origin/{branch}"
        if not (repo.file(theirs, MARKER) or repo.file(theirs, "_index.md")):
            return _no("not_an_aikb")
        for path in repo.paths("ls-tree", "-r", "-z", "--name-only", theirs):  # Mac and Windows do not tell .AIKB from .aikb
            top = path.partition("/")[0]
            own = (".aikb", record_sync.ledger.DIR)
            if device_grants.is_grants(path) or top not in own and device_grants.same_name(top) in own:
                return _no("unsafe")  # nobody else's repository decides what an assistant may see here
        repo.out("symbolic-ref", "HEAD", f"refs/heads/{branch}")
        repo.out("checkout", "-q", "-B", branch, "--track", f"origin/{branch}", timeout=1800)
        if record_sync.ledger.is_link(part / ".aikb") or os.path.lexists(part / device_grants.GRANTS):  # whatever its name was
            return _no("unsafe")
        if device_grants.ensure_local_exclusion(part):
            raise OSError("cannot keep access rights out of Git")
        empty = folder.exists()
        if empty:
            folder.rmdir()
        try:
            _move(part, folder)
        except OSError:
            if empty:
                folder.mkdir(exist_ok=True)
            raise
        return {"status": "ok", "path": str(folder)}
    except Stop as stop:
        return _no(stop.status if stop.status == "unreachable" else "failed")
    except (OSError, ValueError, subprocess.SubprocessError):
        return _no("failed")
    finally:
        if os.path.lexists(part):
            with suppress(OSError):
                filelock.remove_tree(part)
        if not folder.exists():
            with suppress(OSError):
                for parent in made:
                    parent.rmdir()
